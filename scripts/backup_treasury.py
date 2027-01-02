#!/usr/bin/env python3
import sys,os,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from treasury.paths import Paths
from treasury.backup_job import execute,BackupCommandError
from treasury.sync_core import LedgerError,now
os.umask(0o077)
paths=Paths()
try:result=execute(paths,'--verify-remote' in sys.argv)
except Exception as exc:
    result={'status':'error','reason':exc.category if isinstance(exc,LedgerError) else 'backup_failed'}
    if isinstance(exc,BackupCommandError):result['diagnostic']=exc.diagnostic
result['checked_at']=now();target=paths.state/'backup-status.json';tmp=target.with_suffix('.tmp');tmp.write_text(json.dumps(result));tmp.chmod(0o600);os.replace(tmp,target)
print(json.dumps(result));raise SystemExit(1 if result.get('status')=='error' else 0)
