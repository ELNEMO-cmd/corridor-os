#!/usr/bin/env python3
"""Offline CPU LoRA SFT; reads only the explicitly supplied synthetic train/dev splits."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import time
os.environ.update(CUDA_VISIBLE_DEVICES='', HIP_VISIBLE_DEVICES='', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
from hybrid_decision import SYMBOLS, prompt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base', default='/home/kullanici/models/Qwen3.5-0.8B-base')
    p.add_argument('--data', type=Path, default=Path('integrations/vev/training'))
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--epochs', type=int, default=1)
    p.add_argument('--threads', type=int, default=16)
    args = p.parse_args()
    import torch
    from transformers import AutoModelForImageTextToText, AutoTokenizer
    from peft import LoraConfig, get_peft_model
    torch.set_num_threads(args.threads)
    torch.manual_seed(20261218)
    random.seed(20261218)
    train, dev = [[json.loads(line) for line in (args.data/name).read_text().splitlines()] for name in ('train.jsonl', 'dev.jsonl')]
    assert not ({r['group_id'] for r in train} & {r['group_id'] for r in dev})
    args.output.mkdir(parents=True, exist_ok=True)
    tok = AutoTokenizer.from_pretrained(args.base, local_files_only=True)
    model = AutoModelForImageTextToText.from_pretrained(args.base, dtype=torch.float32, device_map='cpu', local_files_only=True)
    model = get_peft_model(model, LoraConfig(r=4, lora_alpha=8, target_modules=['q_proj', 'v_proj', 'in_proj_qkv'], lora_dropout=0.0, bias='none'))
    assert all(p.device.type == 'cpu' for p in model.parameters())
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=2e-4)
    def encode(row):
        question = next(iter(row['questions']))
        criteria = row['questions'][question]['criteria']
        index = list(criteria).index(row['expected_output'][question])
        ids = tok.encode(SYMBOLS[index], add_special_tokens=False)
        assert len(ids) == 1
        return tok(prompt(row['state'], criteria), return_tensors='pt'), ids[0]
    encoded = [encode(row) for row in train]
    start = time.monotonic()
    log = dict(base=args.base, device='cpu', threads=args.threads, train=len(train), dev=len(dev), epochs=args.epochs,
               seed=20261218, data_sha256={name:hashlib.sha256((args.data/name).read_bytes()).hexdigest() for name in ('train.jsonl','dev.jsonl')}, steps=[])
    model.train()
    for epoch in range(args.epochs):
        random.shuffle(encoded)
        for inputs, target in encoded:
            opt.zero_grad(set_to_none=True)
            logits = model(**inputs, use_cache=False, logits_to_keep=1).logits[:, -1]
            loss = torch.nn.functional.cross_entropy(logits, torch.tensor([target]))
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1)
            opt.step()
            log['steps'].append(float(loss.detach()))
            if len(log['steps']) % 10 == 0:
                print(json.dumps(dict(step=len(log['steps']), loss=log['steps'][-1], seconds=time.monotonic()-start)), flush=True)
        model.save_pretrained(args.output)
        (args.output/'training.json').write_text(json.dumps(log, indent=2))
    log['train_seconds'] = time.monotonic()-start
    model.eval()
    correct = 0
    symbols = [tok.encode(s, add_special_tokens=False)[0] for s in SYMBOLS]
    with torch.inference_mode():
        for row in dev:
            inputs, target = encode(row)
            n = len(next(iter(row['questions'].values()))['criteria'])
            logits = model(**inputs, use_cache=False, logits_to_keep=1).logits[0, -1, symbols[:n]]
            correct += symbols[logits.argmax().item()] == target
    log.update(dev_correct=correct, peak_rss_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024, seconds=time.monotonic()-start)
    (args.output/'training.json').write_text(json.dumps(log, indent=2))
    print(json.dumps({k:v for k,v in log.items() if k != 'steps'}), flush=True)


if __name__ == '__main__':
    main()
