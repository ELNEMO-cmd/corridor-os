#!/usr/bin/env python3
"""Socket-free llama-mtmd-cli CPU control for the 11 vision cases.

Each case gets a fresh process and sampler. Act and observe use separate grammars.
Times include image loading, vision encoding, prefill and decode, exclude model
load and system-prompt initialization. CLI is experimental, not a deployment.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import select
import statistics
import subprocess
import tempfile
import time

os.environ.update(CUDA_VISIBLE_DEVICES='', HIP_VISIBLE_DEVICES='')
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('bench', ROOT/'image/bench-local-vision.py')
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--cli', type=Path, required=True)
    p.add_argument('--model', type=Path, required=True)
    p.add_argument('--mmproj', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--threads', type=int, default=16)
    p.add_argument('--timeout', type=int, default=240)
    p.add_argument('--limit', type=int, default=11)
    args = p.parse_args()
    args.output.parent.mkdir(exist_ok=True, parents=True)
    doc = dict(device='cpu', profile='qwen3-vl', threads=args.threads, results=[],
               timing='fresh CLI/sampler per case; excludes load and system prompt init',
               cli=str(args.cli), model=str(args.model), mmproj=str(args.mmproj))
    grammar = (ROOT/'integrations/local-vision/freefall.gbnf').read_text()
    system = (ROOT/'assistant-rs/src/local_prompt.txt').read_text()
    peak = 0

    def save():
        values = sorted(r['seconds'] for r in doc['results'] if 'error' not in r)
        doc['summary'] = dict(correct=sum(r.get('correct', False) for r in doc['results']),
            total=len(doc['results']), median_seconds=statistics.median(values) if values else None,
            p95_seconds=values[-1] if values else None, p95_method='nearest-rank n<=11', peak_rss_mib=peak)
        args.output.parent.mkdir(exist_ok=True, parents=True)
        temporary = args.output.with_name(args.output.name+'.tmp')
        temporary.write_text(json.dumps(doc, ensure_ascii=False, indent=2)+'\n')
        temporary.replace(args.output)

    with tempfile.TemporaryDirectory(prefix='decision-qwen-') as tmp:
        for fixture in bench.cases()[:args.limit]:
            mode = 'observe' if fixture['id']=='completed' else 'act'
            selected = [fixture]
            rules = grammar.replace(' | "done " string', '') if mode=='act' else '\n'.join(
                'command ::= "say " string | "done " string' if line.startswith('command ::=') else line
                for line in grammar.splitlines())
            cmd = [str(args.cli), '-m', str(args.model), '--mmproj', str(args.mmproj), '-ngl', '0',
                   '--device', 'none', '--no-mmproj-offload', '--no-op-offload', '--offline',
                   '-t', str(args.threads), '-tb', str(args.threads), '-c', '4096', '-n', '160',
                   '--temp', '0', '--log-colors', 'off', '--grammar', rules, '-sys', system]
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, env=dict(os.environ, MTMD_TEST_RESPONSE_MARKER='DECISION_RESPONSE'))
            log = args.output.with_suffix(f'.{fixture["id"]}.log').open('wb')

            def until_prompt():
                nonlocal peak
                end = time.monotonic()+args.timeout
                raw = b''
                while not raw.endswith(b'\n> '):
                    if time.monotonic() > end:
                        raise TimeoutError('CLI prompt timeout')
                    ready,_,_ = select.select([proc.stdout], [], [], min(1, max(0, end-time.monotonic())))
                    try:
                        status = Path(f'/proc/{proc.pid}/status').read_text()
                        found = re.search(r'^VmHWM:\s+(\d+)', status, re.M)
                        if found: peak = max(peak, int(found[1])/1024)
                    except (FileNotFoundError, ProcessLookupError):
                        pass
                    if ready:
                        chunk = os.read(proc.stdout.fileno(), 65536)
                        if not chunk:
                            raise RuntimeError(f'CLI exited {proc.poll()}: '+raw[-2000:].decode(errors='replace'))
                        log.write(chunk); log.flush(); raw += chunk
                return raw.decode(errors='replace')

            def send(line):
                proc.stdin.write((line+'\n').encode()); proc.stdin.flush()
                return until_prompt()

            try:
                t = time.monotonic(); until_prompt()
                doc.setdefault('load_seconds_by_case', {})[fixture['id']] = time.monotonic()-t
                for case in selected:
                    send('/clear')
                    path = Path(tmp)/'screen.jpg'; path.write_bytes(case['image'])
                    start = time.monotonic()
                    row = dict(case=case['id'], mode=mode)
                    try:
                        send('/image '+str(path))
                        raw = send(case['task']+' Use normalized 0..1000 coordinates for X and Y.')
                        seconds = time.monotonic()-start
                        lines = re.findall(r'^(?:click|say|done|type|press|scroll|wait|open|move|double|drag) .+$', raw, re.M)
                        answer = '\n'.join(lines).strip()
                        def point(m):
                            x,y = map(int,m.groups())
                            return f'click {round(x*(case["width"]-1)/1000)} {round(y*(case["height"]-1)/1000)}' if 0<=x<=1000 and 0<=y<=1000 else 'invalid-coordinate'
                        pixel = re.sub(r'^click (\d+) (\d+)', point, answer, flags=re.M)
                        row.update(seconds=seconds, answer=answer, pixel_answer=pixel, correct=bench.score(pixel,case))
                    except Exception as e:
                        row.update(seconds=time.monotonic()-start, correct=False, error=str(e))
                    doc['results'].append(row); save()
                    print(json.dumps(row, ensure_ascii=False), flush=True)
                    if 'error' in row: break
            except Exception as e:
                doc[f'{mode}_error'] = str(e); save()
                print(str(e), flush=True)
            finally:
                if proc.poll() is None: proc.kill()
                proc.wait(); log.close()
    save()
    print(json.dumps(doc['summary']), flush=True)


if __name__ == '__main__':
    main()
