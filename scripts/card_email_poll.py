#!/usr/bin/env python3
import sys,os,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from treasury.card_mail import poll,write
from treasury.paths import Paths
from treasury.sync_core import LedgerError,now
os.umask(0o077);paths=Paths().check()
try:result=poll(paths)
except Exception as e:
 result=dict(status='error',reason=getattr(e,'category','card_email_unavailable'),checked_at=now());write(paths.state/'card-email-status.json',result)
print(json.dumps({k:v for k,v in result.items() if k!='items'}));raise SystemExit(1 if result['status']=='error' else 0)
