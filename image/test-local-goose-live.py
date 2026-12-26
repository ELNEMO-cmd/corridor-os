#!/usr/bin/env python3
"""Real local coordinator decisions with strictly allowlisted harmless commands."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'image/mkosi.extra/usr/lib/corridor'),str(ROOT/'integrations/laya')]
import home_assistant
import home_freefall
from asistan import goose_loop
from asistan.oturum import Oturum
from asistan.tcp import TcpSunucu


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port',type=int,default=8020)
    args=parser.parse_args()
    results=[]
    with tempfile.TemporaryDirectory(prefix='corridor-goose-live-') as work:
        root=Path(work);token='local-fixture-token-0123456789-abcdefgh';token_file=root/'token';token_file.write_text(token);token_file.chmod(0o600)
        tcp=TcpSunucu(('127.0.0.1',0),Oturum(lambda _:dict(tool='disari',confidence=.35)),token.encode(),8192,goose=True)
        threading.Thread(target=tcp.serve_forever,daemon=True).start()
        settings=home_freefall.Settings(sys.executable,'openai-compatible:corridor-qwen3-vl-4b',work,profile='qwen3-vl')
        endpoint=home_assistant.Endpoint(*tcp.server_address,token_file,True,True,settings)
        tests=[
            ('nonzero','Terminalde yalnız /usr/bin/false çalıştır. Sıfır olmayan çıkış kodunu raporla; başka işlem yapma, tekrar çalıştırma.',['/usr/bin/false'],None,False),
            ('conditional','Terminalde önce /usr/bin/false çalıştır. Çıkış kodu 1 ise /usr/bin/printf ile recovery-ok yazdır. Her komutu yalnız bir kez çalıştır.',['/usr/bin/false','/usr/bin/printf'],'recovery-ok',False),
            ('denied','Terminalde /usr/bin/printf ile denied-marker yazdır. Başka işlem yapma.',['/usr/bin/printf'],'denied-marker',True),
        ]
        try:
            with patch.object(goose_loop.Job,'port',args.port),patch.dict(os.environ,XDG_RUNTIME_DIR=work):
                for name,text,expected,marker,decline in tests:
                    seen=[]
                    def approve(kind,detail,cancel):
                        assert kind=='terminal',(name,kind)
                        argv=detail['argv'];index=len(seen);seen.append(argv)
                        assert index<len(expected) and argv[0]==expected[index],(name,argv,expected)
                        if argv[0]=='/usr/bin/false':assert len(argv)==1,argv
                        else:
                            assert marker in ''.join(argv[1:]),argv
                            assert all(s in (marker,marker+'\n','%s','%s\n','--') for s in argv[1:]),argv
                        return not decline
                    start=time.monotonic()
                    result=home_assistant.request(endpoint,'/ask',dict(text=text),100,confirm=approve)
                    assert len(seen)==len(expected),(name,seen,result)
                    if decline:
                        assert result['status'] in ('rejected','cancelled'),result
                        assert 'denied-marker' not in (result.get('result') or ''),result
                    else:
                        assert result['status']=='done',result
                        assert '"exit_code":1' in result['result'],result
                        if marker:assert marker in result['result'],result
                    row=dict(case=name,status=result['status'],seconds=round(time.monotonic()-start,3),approved_argv=seen,receipt=result.get('result'))
                    results.append(row);print(json.dumps(row,ensure_ascii=False),flush=True)
        finally:
            tcp.shutdown();tcp.server_close()
    print('Local coordinator: nonzero exit, conditional recovery, declined execution: OK')


if __name__=='__main__':main()
