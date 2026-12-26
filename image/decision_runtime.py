"""Offline CPU loaders shared by the decision pilot and loopback service."""
import json
import os
from pathlib import Path
import sys
import tempfile

os.environ.update(CUDA_VISIBLE_DEVICES='', HIP_VISIBLE_DEVICES='', HF_HUB_OFFLINE='1',
                  TRANSFORMERS_OFFLINE='1')


def load_vev(path, code, *, quantize=False, pixels=147456, prefix=4096, single_read=False):
    import torch
    sys.path.insert(0, str(code))
    import vev.model as vm
    # Transformers 5.27 validates image placeholders even on text-only processor
    # calls. Use the upstream full encoder per row on that release.
    import transformers
    if tuple(map(int, transformers.__version__.split('.')[:2])) >= (5, 27):
        vm.encode_rows = lambda processor, texts, images, device=None: [
            vm.encode_row(processor, text, images) for text in texts]
    engine = vm.CheckpointEngine(str(path), dtype='fp32', device='cpu', prefix_min_tokens=prefix)
    engine.max_image_pixels = pixels
    if single_read:
        engine.image_read = ''
        engine.read_twice = ''
    if quantize:
        engine.model.backbone = torch.ao.quantization.quantize_dynamic(
            engine.model.backbone, {torch.nn.Linear}, dtype=torch.qint8)
    assert all(p.device.type == 'cpu' for p in engine.model.parameters())
    return engine


def load_readpoint(adapter, base, *, pixels=147456, quantize=False):
    if quantize:
        raise ValueError('INT8 is supported for Vev; ReadPoint packed-tree closures require FP32 here')
    import torch
    sys.path.insert(0, str(adapter))
    from fast_read import FastReader
    # Upstream obtains the base id from the adapter. A temporary local view
    # redirects it without modifying weights or the source adapter.
    with tempfile.TemporaryDirectory(prefix='readpoint-') as tmp:
        target = Path(tmp)
        for entry in Path(adapter).iterdir():
            if entry.name != 'adapter_config.json':
                (target/entry.name).symlink_to(entry.resolve())
        config = json.loads((Path(adapter)/'adapter_config.json').read_text())
        config['base_model_name_or_path'] = str(Path(base).resolve())
        (target/'adapter_config.json').write_text(json.dumps(config))
        reader = FastReader(str(target), max_pixels=pixels, device='cpu',
                            dtype=torch.float32, max_graphs=0, pad=1)
    # New Transformers versions expose CPU delta rules at module scope rather
    # than on each layer, while upstream fast_read expects layer attributes.
    from transformers.models.qwen3_5 import modeling_qwen3_5 as qwen
    for module in reader.model.modules():
        if type(module).__name__.endswith('GatedDeltaNet'):
            if not hasattr(module, 'chunk_gated_delta_rule'):
                module.chunk_gated_delta_rule = qwen.torch_chunk_gated_delta_rule
                module.recurrent_gated_delta_rule = qwen.torch_recurrent_gated_delta_rule
    assert all(p.device.type == 'cpu' for p in reader.model.parameters())
    return reader
