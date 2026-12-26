#!/usr/bin/env python3
"""Select the local visual backend without replacing Laya/token/permission settings."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import tomllib


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',default='corridor-qwen3-vl-4b')
    args=parser.parse_args()
    if not re.fullmatch(r'[a-z0-9-]{1,100}',args.model):parser.error('Invalid local model alias.')
    path=Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')/'corridor/assistant.toml'
    original=path.read_text();before=tomllib.loads(original)
    if 'freefall' not in before:raise SystemExit('Install/configure the assistant before selecting its model.')
    match=re.search(r'(?m)^\[freefall\][ \t]*$',original)
    if not match:raise SystemExit('Ambiguous Freefall table.')
    start=match.end();next_table=re.search(r'(?m)^\[',original[start:]);end=start+next_table.start() if next_table else len(original)
    section=original[start:end]
    for key,value in (('provider','openai-compatible:'+args.model),('profile','qwen3-vl')):
        pattern=rf'(?m)^[ \t]*{key}[ \t]*=.*$';line=key+' = '+json.dumps(value)
        section=re.sub(pattern,lambda _:line,section,count=1) if re.search(pattern,section) else '\n'+line+'\n'+section
    changed=original[:start]+section+original[end:];after=tomllib.loads(changed)
    assert after['freefall']['profile']=='qwen3-vl'
    for key in ('host','port','execute','agent','token_file'):assert after.get(key)==before.get(key)
    backup=path.with_suffix('.toml.before-local-vision')
    if not backup.exists():shutil.copy2(path,backup);backup.chmod(0o600)
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=path.parent,delete=False) as f:
        f.write(changed);f.flush();os.fsync(f.fileno());temp=Path(f.name)
    temp.chmod(0o600);os.replace(temp,path)
    print('Local visual model selected:',args.model)


if __name__=='__main__':main()
