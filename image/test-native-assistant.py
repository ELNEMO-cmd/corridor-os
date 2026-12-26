#!/usr/bin/env python3
"""Black-box scenarios against the real Rust process; no models or user desktop."""
import http.client,json,os,select,signal,socket,subprocess,sys,tempfile,time,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BIN=Path(os.environ.get('CORRIDOR_ASSISTANT_BIN',ROOT/'assistant-rs/target/release/corridor-assistant'))
class Native(unittest.TestCase):
 def setUp(self):
  self.tmp=self.enterContext(tempfile.TemporaryDirectory()); self.root=Path(self.tmp)
  self.env=dict(os.environ,XDG_RUNTIME_DIR=self.tmp,OPENAI_API_KEY='NATIVE-SECRET',PYTHONPATH='NOT-INHERITED')
 def start(self,request):
  p=subprocess.Popen([str(BIN),'worker'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=self.env,start_new_session=True)
  self.addCleanup(self.cleanup,p)
  p.stdin.write((json.dumps(request,ensure_ascii=False)+'\n').encode());p.stdin.flush();return p
 def cleanup(self,p):
  if p.poll() is None:
   os.killpg(p.pid,signal.SIGKILL);p.wait()
  for f in (p.stdin,p.stdout,p.stderr):
   if f and not f.closed:f.close()
 def read(self,p,timeout=6):
  if not select.select([p.stdout],[],[],timeout)[0]:self.fail('native response timeout')
  raw=p.stdout.readline()
  if not raw:self.fail('native closed without a result: '+str(p.poll()))
  return json.loads(raw)
 def terminal(self,argv,approve=True,**args):
  p=self.start(dict(op='terminal',text=json.dumps(dict(argv=argv,**args)),settings=dict(cwd=self.tmp,terminal=True,execute=True,provider='fake:demo',timeout=30)))
  event=self.read(p)
  if event['event']=='result':return event
  self.assertEqual(event['kind'],'terminal'); self.assertEqual(event['detail']['cwd'],str(self.root.resolve()))
  p.stdin.write((json.dumps(dict(op='approve',id=event['id'],approve=approve))+'\n').encode());p.stdin.flush()
  return self.read(p)
 def test_stdout_stderr_exit_code(self):
  r=self.terminal([sys.executable,'-c',"import sys;print('çıktı');print('hata',file=sys.stderr);sys.exit(7)"])
  self.assertEqual(r['status'],'done');v=json.loads(r['result']);self.assertEqual(v['exit_code'],7);self.assertIn('çıktı',v['output']);self.assertIn('hata',v['output'])
 def test_declined_is_no_execution(self):
  file=self.root/'never';r=self.terminal(['/usr/bin/touch',str(file)],False);self.assertEqual(r['status'],'cancelled');self.assertFalse(file.exists())
 def test_secret_and_loader_environment_not_inherited(self):
  r=self.terminal([sys.executable,'-c',"import os;print(os.getenv('OPENAI_API_KEY'));print(os.getenv('PYTHONPATH'))"])
  self.assertEqual(json.loads(r['result'])['output'],'None\nNone\n')
 def test_large_output_is_valid_truncated_json(self):
  r=self.terminal([sys.executable,'-c',"print('ışık'*100000);print('END-MARKER')"])
  v=json.loads(r['result']);self.assertEqual(v['exit_code'],0);self.assertTrue(v['truncated']);self.assertIn('END-MARKER',v['output']);self.assertLessEqual(len(r['result']),6000)
 def test_shell_metacharacters_are_literal_argv(self):
  r=self.terminal(['/usr/bin/printf','%s','; touch '+str(self.root/'injected')+' $(id) `id`'])
  self.assertIn('$(id)',json.loads(r['result'])['output']);self.assertFalse((self.root/'injected').exists())
 def test_explicit_shell_can_work_when_approved(self):
  r=self.terminal(['/bin/sh','-c','printf test-shell'])
  self.assertEqual(json.loads(r['result'])['output'],'test-shell')
 def test_cwd_is_real_and_resolved(self):
  link=self.root/'link';link.symlink_to(self.root,target_is_directory=True)
  p=self.start(dict(op='terminal',text=json.dumps(dict(argv=['/usr/bin/pwd'],cwd=str(link))),settings=dict(cwd=self.tmp,execute=True,terminal=True)))
  e=self.read(p);self.assertEqual(e['detail']['cwd'],str(self.root));p.stdin.write((json.dumps(dict(op='approve',id=e['id'],approve=True))+'\n').encode());p.stdin.flush();self.assertEqual(json.loads(self.read(p)['result'])['output'].strip(),str(self.root))
 def test_malformed_and_oversized_input(self):
  for raw in [b'\xff\n',b'{}\n',b'not-json\n',b'x'*40000+b'\n']:
   with self.subTest(raw=raw[:12]):
    p=subprocess.Popen([str(BIN),'worker'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=self.env,start_new_session=True)
    self.addCleanup(self.cleanup,p);p.stdin.write(raw);p.stdin.flush();self.assertEqual(self.read(p)['status'],'error')
 def test_schema_refuses_privilege_flags(self):
  for spec in [dict(argv=[]),dict(argv=['id'],shell=True),dict(argv=['id'],timeout=True),dict(argv=['id'],cwd='/not-existing-native-test'),dict(argv=['id'],timeout=121),dict(argv=['id\0'])]:
   with self.subTest(spec=spec):
    p=self.start(dict(op='terminal',text=json.dumps(spec),settings=dict(execute=True,terminal=True,cwd=self.tmp)));self.assertEqual(self.read(p)['status'],'error')
 def test_unknown_vision_profile_is_rejected(self):
  p=self.start(dict(op='terminal',text='{"argv":["id"]}',settings=dict(execute=True,terminal=True,cwd=self.tmp,profile='guess-coordinates')));self.assertEqual(self.read(p)['status'],'error')
 def test_disabled_terminal_never_asks(self):
  p=self.start(dict(op='terminal',text='{"argv":["id"]}',settings=dict(execute=True,terminal=False,cwd=self.tmp)));self.assertEqual(self.read(p)['event'],'result')
 def test_wrong_approval_id_or_type_never_executes(self):
  for response in [dict(id=2,approve=True),dict(id=1,approve=1),dict(id=1,approve='true'),dict(id=1,approve=True,extra=True)]:
   with self.subTest(response=response):
    file=self.root/'bad';p=self.start(dict(op='terminal',text=json.dumps(dict(argv=['/usr/bin/touch',str(file)])),settings=dict(execute=True,terminal=True,cwd=self.tmp)));self.assertEqual(self.read(p)['event'],'confirm');p.stdin.write((json.dumps(dict(op='approve',**response))+'\n').encode());p.stdin.flush();self.assertEqual(self.read(p)['status'],'cancelled');self.assertFalse(file.exists())
 def test_eof_during_approval_never_executes(self):
  file=self.root/'bad';p=self.start(dict(op='terminal',text=json.dumps(dict(argv=['/usr/bin/touch',str(file)])),settings=dict(execute=True,terminal=True,cwd=self.tmp)));self.read(p);p.stdin.close();self.assertEqual(self.read(p)['status'],'error');self.assertFalse(file.exists())
 def test_timeout_and_child_group_cleanup(self):
  marker=self.root/'child';code="import subprocess,time,pathlib;p=subprocess.Popen(['/usr/bin/sleep','60']);pathlib.Path("+repr(str(marker))+").write_text(str(p.pid));time.sleep(60)"
  r=self.terminal([sys.executable,'-c',code],timeout=1);self.assertEqual(r['status'],'error');self.assertTrue(marker.exists());self.gone(int(marker.read_text()))
 def gone(self,pid):
  path=Path(f'/proc/{pid}/stat');end=time.monotonic()+3
  while time.monotonic()<end:
   try:
    if path.read_text().split()[2]=='Z':return
   except (FileNotFoundError,ProcessLookupError):return
   time.sleep(.02)
  self.fail('terminal grandchild is still running')
 def test_busy_and_stop_while_approval_pending(self):
  p=self.start(dict(op='terminal',text='{"argv":["id"]}',settings=dict(execute=True,terminal=True,cwd=self.tmp)));self.read(p)
  other=self.start(dict(op='terminal',text='{"argv":["id"]}',settings=dict(execute=True,terminal=True,cwd=self.tmp)));self.assertIn('meşgul',self.read(other)['message'])
  subprocess.run([str(BIN),'stop'],env=self.env,check=True);self.assertEqual(self.read(p)['status'],'cancelled')
 def test_stop_running_terminal_kills_grandchildren(self):
  marker=self.root/'running';code="import pathlib,subprocess,time;p=subprocess.Popen(['/usr/bin/sleep','60']);pathlib.Path("+repr(str(marker))+").write_text(str(p.pid));time.sleep(60)"
  p=self.start(dict(op='terminal',text=json.dumps(dict(argv=[sys.executable,'-c',code])),settings=dict(execute=True,terminal=True,cwd=self.tmp)))
  e=self.read(p);p.stdin.write((json.dumps(dict(op='approve',id=e['id'],approve=True))+'\n').encode());p.stdin.flush()
  end=time.monotonic()+3
  while not marker.exists() and time.monotonic()<end:time.sleep(.02)
  self.assertTrue(marker.exists());subprocess.run([str(BIN),'stop'],env=self.env,check=True)
  self.assertEqual(self.read(p)['status'],'cancelled');self.gone(int(marker.read_text()))
 def test_parent_death_kills_terminal_grandchildren(self):
  marker=self.root/'orphan';worker=self.root/'worker';childcode="import pathlib,subprocess,time;p=subprocess.Popen(['/usr/bin/sleep','60']);pathlib.Path("+repr(str(marker))+").write_text(str(p.pid));time.sleep(60)"
  req=dict(op='terminal',text=json.dumps(dict(argv=[sys.executable,'-c',childcode])),settings=dict(execute=True,terminal=True,cwd=self.tmp))
  controller="import subprocess,json,time,pathlib;p=subprocess.Popen(["+repr(str(BIN))+",'worker'],stdin=subprocess.PIPE,stdout=subprocess.PIPE);p.stdin.write(("+repr(json.dumps(req))+"+'\\n').encode());p.stdin.flush();e=json.loads(p.stdout.readline());pathlib.Path("+repr(str(worker))+").write_text(str(p.pid));p.stdin.write((json.dumps(dict(op='approve',id=e['id'],approve=True))+'\\n').encode());p.stdin.flush();time.sleep(60)"
  p=subprocess.Popen([sys.executable,'-c',controller],env=self.env);self.addCleanup(lambda: p.kill() if p.poll() is None else None)
  end=time.monotonic()+5
  while not marker.exists() and time.monotonic()<end:time.sleep(.02)
  self.assertTrue(marker.exists());p.kill();p.wait();self.gone(int(marker.read_text()));self.gone(int(worker.read_text()))
 def test_mcp_no_server_cannot_claim_success(self):
  req=dict(jsonrpc='2.0',id=1,method='tools/call',params=dict(name='x'))
  r=subprocess.run([str(BIN),'mcp',str(self.root/'missing')],input=(json.dumps(req)+'\n').encode(),capture_output=True,env=self.env,timeout=5)
  self.assertIn('error',json.loads(r.stdout))

class Provider(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.tmp=tempfile.TemporaryDirectory();cls.root=Path(cls.tmp.name)
  key=cls.root/'key';key.write_text('fixture-token-0123456789-abcdefghijk');key.chmod(0o600)
  cli=cls.root/'codex'
  cli.write_text('#!'+sys.executable+'\n'+'''import json,sys
assert '--disable' in sys.argv and 'shell_tool' in sys.argv
if 'features' in sys.argv:
 print('shell_tool stable true');sys.exit()
if 'mcp' in sys.argv:
 print('[]');sys.exit()
def send(v):print(json.dumps(v),flush=True)
for line in sys.stdin:
 v=json.loads(line);m=v.get('method');i=v.get('id')
 if m=='initialize':result={}
 elif m=='initialized':continue
 elif m=='account/read':result={'account':{'type':'chatgpt'}}
 elif m=='mcpServerStatus/list':result={'data':[],'nextCursor':None}
 elif m=='thread/start':
  assert v['params']['sandbox']=='read-only'
  result={'thread':{'id':'fixture'}}
 elif m=='turn/start':
  send({'id':i,'result':{'turn':{'id':'turn'}}})
  send({'id':900,'method':'item/tool/call','params':{'threadId':'fixture','tool':'freefall_commands','callId':'call','arguments':{'lines':['done "fixture-ok"']}}})
  continue
 elif i==900:
  send({'method':'turn/completed','params':{'threadId':'fixture','turn':{'status':'completed'}}});continue
 else:raise RuntimeError('unexpected RPC '+str(m))
 send({'id':i,'result':result})
'''.replace("assert '--disable' in sys.argv and 'shell_tool' in sys.argv", "assert 'features' in sys.argv or ('--disable' in sys.argv and 'shell_tool' in sys.argv)"))
  cli.chmod(0o700)
  with socket.socket() as s:s.bind(('127.0.0.1',0));cls.port=s.getsockname()[1]
  cls.p=subprocess.Popen([str(BIN),'provider','--token-file',str(key),'--port',str(cls.port)],env=dict(os.environ,FREEFALL_CODEX_BIN=str(cli)),stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
  end=time.monotonic()+3
  while time.monotonic()<end:
   try:
    with socket.create_connection(('127.0.0.1',cls.port),.1):break
   except OSError:time.sleep(.02)
 @classmethod
 def tearDownClass(cls):
  cls.p.terminate();cls.p.wait(timeout=3);cls.p.stderr.close();cls.tmp.cleanup()
 def request(self,method='GET',path='/health',body=None,token='fixture-token-0123456789-abcdefghijk',headers=None):
  c=http.client.HTTPConnection('127.0.0.1',self.port,timeout=8)
  try:
   c.request(method,path,body,dict(Authorization='Bearer '+token,**(headers or {})))
   r=c.getresponse();return r.status,r.read()
  finally:c.close()
 def test_auth_health_and_paths(self):
  self.assertEqual(self.request()[0],200)
  self.assertEqual(self.request(token='wrong')[0],403)
  self.assertEqual(self.request(path='/no')[0],404)
 def test_sequential_plans_survive_handler_exit(self):
  for _ in range(3):
   status,body=self.request('POST','/v1/chat/completions',json.dumps(dict(stream=True,messages=[dict(role='user',content='synthetic')])) )
   self.assertEqual(status,200,body);self.assertIn(b'fixture-ok',body);self.assertIn(b'[DONE]',body)
 def test_bad_stream_and_body_limits(self):
  self.assertEqual(self.request('POST','/v1/chat/completions','{}')[0],400)
  self.assertEqual(self.request('POST','/v1/chat/completions',headers={'Content-Length':'4000001'})[0],413)
 def test_duplicate_lengths_and_chunking_rejected(self):
  for header in ['Content-Length: 1\r\nContent-Length: 2','Transfer-Encoding: chunked']:
   with socket.create_connection(('127.0.0.1',self.port),2) as s:
    s.sendall(('POST /v1/chat/completions HTTP/1.1\r\nAuthorization: Bearer fixture-token-0123456789-abcdefghijk\r\n'+header+'\r\n\r\n').encode());self.assertIn(b'400',s.makefile('rb').readline())
if __name__=='__main__':unittest.main()
