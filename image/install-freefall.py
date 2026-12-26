#!/usr/bin/env python3
"""Install the Rust runtime as the desktop user, including persistent noexec-home support."""
import argparse,hashlib,json,os,shutil,tempfile,tomllib,re
from pathlib import Path

def atomic(path,text):
 with tempfile.NamedTemporaryFile(mode='w',dir=path.parent,delete=False,encoding='utf-8') as f:
  f.write(text);f.flush();os.fsync(f.fileno());tmp=Path(f.name)
 tmp.chmod(0o600);os.replace(tmp,path)

def main():
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument('--binary',type=Path,default=Path(__file__).resolve().parents[1]/'assistant-rs/target/release/corridor-assistant')
 parser.add_argument('--grim',type=Path)
 parser.add_argument('--configure',action='store_true')
 parser.add_argument('--provider',default='openai-compatible:corridor-qwen3-vl-4b')
 parser.add_argument('--profile',choices=('freefall','qwen3-vl'),default='qwen3-vl')
 args=parser.parse_args()
 if os.getuid()==0:parser.error('Masaüstü kullanıcısıyla çalıştırın.')
 source=args.binary.resolve(strict=True)
 if not source.is_file() or source.stat().st_mode&0o022:parser.error('Rust ikilisinin izinleri geçersiz.')
 root=Path.home()/'.local/share/corridor/freefall';root.mkdir(parents=True,mode=0o700,exist_ok=True)
 folder=root/'bin';folder.mkdir(mode=0o700,exist_ok=True)
 manifest={}
 for name,path in [('corridor-assistant',source)]+([('grim',args.grim.resolve(strict=True))] if args.grim else []):
  raw=path.read_bytes();manifest[name]=hashlib.sha256(raw).hexdigest()
  with tempfile.NamedTemporaryFile(dir=folder,delete=False) as f:f.write(raw);tmp=Path(f.name)
  tmp.chmod(0o700);os.replace(tmp,folder/name)
 # Preserve a previously installed native capture helper during upgrades.
 if 'grim' not in manifest and (folder/'grim').is_file():manifest['grim']=hashlib.sha256((folder/'grim').read_bytes()).hexdigest()
 atomic(root/'native.json',json.dumps(manifest))
 if args.configure:
  path=Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')/'corridor/assistant.toml'
  original=path.read_text();cfg=tomllib.loads(original)
  backup=path.with_suffix('.toml.before-rust')
  if not backup.exists():shutil.copy2(path,backup);backup.chmod(0o600)
  if 'freefall' not in cfg:
   changed=original+'\n[freefall]\nenabled = true\nprovider = '+json.dumps(args.provider)+'\nprofile = '+json.dumps(args.profile)+'\nbinary = "runtime"\nterminal = true\nconfirm_screen = true\n'
  else:
   match=re.search(r'(?m)^\[freefall\][ \t]*$',original)
   if not match:raise SystemExit('Freefall tablo başlığı belirsiz; ikili kuruldu, ayarlar değiştirilmedi.')
   start=match.end();next_table=re.search(r'(?m)^\[',original[start:]);end=start+next_table.start() if next_table else len(original)
   section=original[start:end]
   if 'binary' in cfg['freefall']:section=re.sub(r'(?m)^[ \t]*binary[ \t]*=.*$','binary = "runtime"',section,count=1)
   else:section='\nbinary = "runtime"\n'+section
   changed=original[:start]+section+original[end:]
  for key in ('execute','agent'):
   if key not in cfg:changed=key+' = true\n'+changed
  updated=tomllib.loads(changed)
  if updated['freefall']['binary']!='runtime':raise SystemExit('Ayar doğrulaması başarısız.')
  atomic(path,changed)
 print('Rust runtime installed:',folder/'corridor-assistant')
 print('Python virtual environment is not used by the native executor.')
if __name__=='__main__':main()
