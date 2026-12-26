"""Replay local raw PCM through the real KWS; no device, server or playback.

Labels JSON contains {start,end} seconds. Replay is a detector benchmark, not
an end-to-end command session. Hits have a 1 s refractory interval. Matching is
one-to-one within start-0.3 .. end+1.0; overlapping labels need manual review.
"""
import argparse
import json
import os
os.environ['CUDA_VISIBLE_DEVICES']=''
import sys
from pathlib import Path
import time


def measure(raw,labels,models):
    from asistan.uyandir import Modeller
    rows=json.loads(labels.read_text())
    pcm=raw.read_bytes()
    detector=Modeller(models).akis()
    hits=[]
    started=time.process_time()
    for i in range(0,len(pcm),1280):
        if detector(pcm[i:i+1280].ljust(1280,b'\0')):
            stamp=(i+1280)/32000
            if not hits or stamp-hits[-1]>1:
                hits.append(stamp)
    cpu=time.process_time()-started
    matched=set();false=[]
    for t in hits:
        possible=[(i,r) for i,r in enumerate(rows) if r['start']-.3<=t<=r['end']+1.0]
        if possible:
            matched.add(min(possible,key=lambda ir:abs(t-ir[1]['end']))[0])
        else:false.append(round(t,3))
    intervals=sorted((max(0,r['start']-.3),min(len(pcm)/32000,r['end']+1)) for r in rows)
    merged=[]
    for a,b in intervals:
        if merged and a<=merged[-1][1]:merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
        else:merged.append((a,b))
    negative_hours=(len(pcm)/32000-sum(b-a for a,b in merged))/3600
    return dict(positive_count=len(rows),detected=len(matched),recall=round(len(matched)/max(1,len(rows)),4),
        false_alarms=len(false),false_at=false,negative_hours=round(negative_hours,5),
        false_per_hour=round(len(false)/negative_hours,3),audio_seconds=len(pcm)/32000,cpu_seconds=round(cpu,3))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('raw',type=Path);p.add_argument('labels',type=Path);p.add_argument('models',type=Path)
    a=p.parse_args();print(json.dumps(measure(a.raw,a.labels,a.models),indent=2))
