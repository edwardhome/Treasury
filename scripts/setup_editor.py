#!/usr/bin/env python3
"""Provision owner-only editing key and review directory. Never print the key."""
import os,secrets,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT/'src'),str(ROOT)]
from treasury.paths import Paths,check_path
os.umask(0o077)
p=Paths().check(True)
root=p.data/'reviews';root.mkdir(mode=0o700,exist_ok=True);check_path(root,True)
key=p.config/'editor.key'
if key.is_symlink():raise SystemExit('Key symlink rejected')
if not key.exists():
    with key.open('x') as f:f.write(secrets.token_urlsafe(32)+'\n')
    key.chmod(0o600)
check_path(key,False)
from treasury.review_editor import store
store(p).close()
print('Editor provisioned. Key path: '+str(key))
