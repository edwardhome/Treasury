#!/usr/bin/env python3
import sys,os,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from treasury.paths import Paths
from treasury.daily_job import execute
from treasury.sync_core import LedgerError,now
os.umask(0o077);paths=Paths()
try:result=dict(status='ok',**execute(paths))
except Exception as e:result=dict(status='error',reason=e.category if isinstance(e,LedgerError) else 'close_failed')
result['checked_at']=now();target=paths.state/'daily-status.json';tmp=target.with_suffix('.tmp');tmp.write_text(json.dumps(result));tmp.chmod(0o600);os.replace(tmp,target)
print(json.dumps(result));raise SystemExit(1 if result['status']=='error' else 0)
