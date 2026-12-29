#!/usr/bin/env python3
"""Offline verification; deny SDK imports and networking in test subprocesses."""
import os,subprocess,sys,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
GUARD='''import importlib.abc,sys,socket
class BlockSDK(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname.split('.')[0] in ('fubon_neo','esun_trade'):raise ModuleNotFoundError('offline SDK block')
sys.meta_path.insert(0,BlockSDK())
def denied(*a,**k):raise AssertionError('offline network blocked')
class DeniedSocket(socket.socket):
 def __init__(self,*a,**k):denied()
socket.socket=DeniedSocket
socket.create_connection=denied
socket.getaddrinfo=denied
'''
with tempfile.TemporaryDirectory() as d:
    Path(d,'sitecustomize.py').write_text(GUARD)
    env=dict(os.environ,PYTHONPATH=os.pathsep.join([d,str(ROOT/'src'),str(ROOT)]))
    r=subprocess.run([sys.executable,'-m','unittest','discover','-s','tests','-v'],cwd=ROOT,env=env)
    if r.returncode:raise SystemExit(r.returncode)
    r=subprocess.run([sys.executable,str(ROOT/'treasury'),'demo'],cwd=ROOT,env=env)
    if r.returncode:raise SystemExit(r.returncode)
print('OFFLINE PASS: no broker SDK or network required')
