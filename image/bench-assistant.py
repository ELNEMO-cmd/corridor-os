#!/usr/bin/env python3
"""Compare a declined terminal request, including imports and process shutdown.

No command is executed and no desktop/model is used. GNU time records each worker's peak RSS after exec; this avoids
counting the Python test controller's memory inherited at fork. Alternate implementations to reduce warm-cache ordering bias.
"""
import argparse,json,os,statistics,subprocess,tempfile,time
from pathlib import Path

def sample(command,env):
    request=dict(op='terminal',text='{"argv":["/usr/bin/true"]}',settings=dict(
        provider='openai-compatible:benchmark',cwd=env['HOME'],execute=True,terminal=True))
    start=time.perf_counter_ns()
    rss_file=Path(env['XDG_RUNTIME_DIR'])/'peak-rss'
    p=subprocess.Popen([os.environ.get('ASSISTANT_BENCH_TIME','/usr/bin/time'),'-f','%M','-o',str(rss_file),*command],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env)
    try:
        p.stdin.write((json.dumps(request)+'\n').encode());p.stdin.flush()
        first=json.loads(p.stdout.readline())
        assert first['event']=='confirm',first
        p.stdin.write((json.dumps(dict(op='approve',id=first['id'],approve=False))+'\n').encode());p.stdin.flush()
        result=json.loads(p.stdout.readline());assert result['status']=='cancelled',result
        _,status,usage=os.wait4(p.pid,0);p.returncode=os.waitstatus_to_exitcode(status)
        assert p.returncode==0
        return dict(ms=(time.perf_counter_ns()-start)/1e6,rss_kib=int(rss_file.read_text().strip()))
    finally:
        if p.poll() is None:p.kill();p.wait()
        p.stdin.close();p.stdout.close()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--native',required=True)
    parser.add_argument('--python',required=True)
    parser.add_argument('--worker',required=True)
    parser.add_argument('--samples',type=int,default=30)
    args=parser.parse_args()
    records={'python':[],'rust':[]}
    commands={'python':[args.python,'-B',args.worker],'rust':[args.native,'worker']}
    with tempfile.TemporaryDirectory() as work:
        env=dict(os.environ,XDG_RUNTIME_DIR=work)
        for i in range(args.samples+1):
            for name in (['python','rust'] if i%2 else ['rust','python']):
                result=sample(commands[name],env)
                if i:records[name].append(result)
    output=dict(scenario='declined terminal request; no model, capture or execution',samples=args.samples)
    for name,rows in records.items():
        ordered=sorted(r['ms'] for r in rows)
        output[name]=dict(median_ms=round(statistics.median(ordered),3),p95_ms=round(ordered[min(len(ordered)-1,int(len(ordered)*.95))],3),peak_rss_kib=max(r['rss_kib'] for r in rows))
    output['binary_bytes']=Path(args.native).stat().st_size
    print(json.dumps(output,indent=2))
if __name__=='__main__':main()
