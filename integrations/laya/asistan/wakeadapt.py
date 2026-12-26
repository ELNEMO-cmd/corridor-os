"""Offline CPU adaptation. Audio/Whisper manifests are local inputs, never uploaded.

Run with the laya venv (torch+onnx). Input JSON: [{start,end}] in seconds,
reviewed/refined by energy VAD. Recordings must be 16 kHz s16le mono.
"""
import argparse
import json
import os
from pathlib import Path
os.environ['CUDA_VISIBLE_DEVICES'] = ''


def fine_tune(model, raw, intervals, output, epochs=16, negatives=()):
    import numpy as np
    import onnx
    from onnx import numpy_helper
    import torch
    from torch import nn
    from .uyandir import LogMel
    torch.set_num_threads(3)
    torch.manual_seed(197)
    rng = np.random.default_rng(197)
    source = onnx.load(str(model))
    weights = {v.name: numpy_helper.to_array(v).copy() for v in source.graph.initializer}
    # The exported checkpoint has BatchNorm folded into the four convolutions.
    net = nn.Sequential(nn.Conv2d(1,12,5,2,2),nn.ReLU(),nn.Conv2d(12,24,3,2,1),nn.ReLU(),
        nn.Conv2d(24,32,3,2,1),nn.ReLU(),nn.Conv2d(32,32,3,1,1),nn.ReLU(),nn.Flatten(),nn.Linear(1024,2))
    nodes = [n for n in source.graph.node if n.op_type in ('Conv','Gemm')]
    with torch.no_grad():
        for layer, node in zip([net[i] for i in (0,2,4,6,9)], nodes):
            layer.weight.copy_(torch.from_numpy(weights[node.input[1]]))
            layer.bias.copy_(torch.from_numpy(weights[node.input[2]]))
    x = np.fromfile(raw,dtype='<i2').astype('float32')/32768
    mel = LogMel()
    features, labels = [], []
    def add(end, positive, augment=False):
        stop = int(end*16000)
        z = np.zeros(15616,dtype='float32')
        a,b = max(0,stop-len(z)), min(stop,len(x))
        if b <= a:return
        z[-(b-a):] = x[a:b]
        if augment:
            z = z*rng.uniform(.65,1.3)+rng.normal(0,rng.uniform(0,.002),len(z)).astype('float32')
        features.append(mel(z));labels.append(int(positive))
    for interval in intervals:
        for _ in range(45):
            add(interval['end']+rng.uniform(.02,.24),True,True)
    # Include normal speech, fan, silence and hard non-keyword utterances.
    for end in np.arange(.98,len(x)/16000,.16):
        if not any(end > r['start']-.4 and end-1.0 < r['end']+.5 for r in intervals):
            add(end,False)
    for sample in negatives:
        previous = x
        x = np.fromfile(sample['raw'], dtype='<i2').astype('float32') / 32768
        for _ in range(160):
            add(rng.uniform(sample['start'] + .15, sample['end'] + .24), False, True)
        x = previous
    X = torch.from_numpy(np.stack(features))[:,None]
    Y = torch.tensor(labels)
    opt=torch.optim.AdamW(net.parameters(),lr=.00015,weight_decay=.01)
    counts=np.bincount(labels,minlength=2)
    balance=torch.tensor(len(labels)/(2*counts),dtype=torch.float32)
    for epoch in range(epochs):
        net.train()
        for ids in torch.randperm(len(Y)).split(64):
            opt.zero_grad();loss=nn.functional.cross_entropy(net(X[ids]),Y[ids],weight=balance)
            loss.backward();opt.step()
    net.eval()
    torch.onnx.export(net,X[:1],str(output),dynamo=False,opset_version=17,input_names=['mel'])
    return dict(seed=197,epochs=epochs,positive_clips=len(intervals),training_windows=counts.tolist(),
                device='cpu',source=str(model),candidate=str(output))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',type=Path,required=True)
    p.add_argument('--raw',type=Path,required=True)
    p.add_argument('--labels',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--epochs',type=int,default=16)
    p.add_argument('--negatives',type=Path,help='Optional local hard-negative manifest: raw,start,end')
    a=p.parse_args()
    print(json.dumps(fine_tune(a.model,a.raw,json.loads(a.labels.read_text()),a.output,a.epochs,json.loads(a.negatives.read_text()) if a.negatives else ()),indent=2))


if __name__=='__main__':main()
