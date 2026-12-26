#!/usr/bin/env python3
"""Install/restore the actual native runtime in a disposable home."""
import json,os,shutil,subprocess,sys,tempfile,tomllib,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'image/mkosi.extra/usr/lib/corridor'))
import home_freefall
BIN=ROOT/'assistant-rs/target/release/corridor-assistant'
class Install(unittest.TestCase):
 def setUp(self):
  self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
  self.env=dict(os.environ,HOME=str(self.root),XDG_RUNTIME_DIR=str(self.root/'run'),XDG_CONFIG_HOME=str(self.root/'.config'))
  self.enterContext(patch.dict(os.environ,self.env,clear=True))
  config=self.root/'.config/corridor';config.mkdir(parents=True)
  self.config=config/'assistant.toml'
  self.original='execute = true\nagent = true\nhost = "existing-host"\n# Keep this comment\n[freefall]\nenabled = true\nprovider = "openai-compatible:existing-model"\nkey_file = "/private/key"\n'
  self.config.write_text(self.original)
 def install(self):
  subprocess.run([sys.executable,str(ROOT/'image/install-freefall.py'),'--binary',str(BIN),'--grim','/usr/bin/grim','--configure'],env=self.env,check=True,capture_output=True)
 def restore(self):return Path(home_freefall.native_binary(SimpleNamespace(binary='runtime')))
 def test_config_preservation_and_idempotent_upgrade(self):
  self.install();self.install();cfg=tomllib.loads(self.config.read_text())
  self.assertEqual(cfg['host'],'existing-host');self.assertEqual(cfg['freefall']['provider'],'openai-compatible:existing-model');self.assertEqual(cfg['freefall']['key_file'],'/private/key');self.assertEqual(cfg['freefall']['binary'],'runtime')
  self.assertIn('# Keep this comment',self.config.read_text());self.assertEqual(self.config.with_suffix('.toml.before-rust').read_text(),self.original)
 def test_cold_restore_runs_without_venv(self):
  self.install();path=self.restore();self.assertEqual(path.stat().st_mode&0o777,0o700)
  first=path.read_bytes();shutil.rmtree(path.parent);path=self.restore();self.assertEqual(path.read_bytes(),first)
  self.assertIn('corridor-assistant',subprocess.check_output([str(path),'version'],text=True))
  self.assertTrue((path.parent/'grim').is_file());self.assertFalse((path.parent.parent/'venv').exists())
 def test_corrupt_persistent_binary_is_rejected(self):
  self.install();(self.root/'.local/share/corridor/freefall/bin/corridor-assistant').write_bytes(b'corrupt')
  with self.assertRaises(ValueError):self.restore()
 def test_bad_manifest_is_rejected(self):
  self.install();manifest=self.root/'.local/share/corridor/freefall/native.json'
  for value in [{},{'../escape':'0'*64},{'corridor-assistant':'z'*64}]:
   manifest.write_text(json.dumps(value))
   with self.assertRaises(ValueError):self.restore()
 def test_writable_explicit_binary_is_rejected(self):
  path=self.root/'unsafe';shutil.copyfile(BIN,path);path.chmod(0o777)
  with self.assertRaises(ValueError):home_freefall.native_binary(SimpleNamespace(binary=str(path)))
 def test_local_model_switch_keeps_permissions_key_and_comments(self):
  self.install();previous=self.config.read_text()
  for _ in range(2):
   subprocess.run([sys.executable,str(ROOT/'integrations/local-vision/configure-laptop.py')],env=self.env,check=True,capture_output=True)
  raw=self.config.read_text();cfg=tomllib.loads(raw)
  self.assertEqual(cfg['freefall']['provider'],'openai-compatible:corridor-qwen3-vl-4b')
  self.assertEqual(cfg['freefall']['profile'],'qwen3-vl')
  self.assertEqual(cfg['freefall']['key_file'],'/private/key');self.assertEqual(cfg['host'],'existing-host')
  self.assertTrue(cfg['execute']);self.assertTrue(cfg['agent']);self.assertIn('# Keep this comment',raw)
  self.assertEqual(raw.count('profile ='),1)
  self.assertEqual(self.config.with_suffix('.toml.before-local-vision').read_text(),previous)
if __name__=='__main__':unittest.main()
