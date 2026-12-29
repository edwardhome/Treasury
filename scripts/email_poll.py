#!/usr/bin/env python3
"""Five-minute worker, staging only. Safe error categories, no mail body logging."""
import sys,os,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from treasury.cli import main
from treasury.paths import Paths
from treasury.storage import connect
from treasury.sync_core import FileLock,now
os.umask(0o077)
result=main(['email','poll','--commit']+sys.argv[1:])
if result:
    try:
        paths=Paths().check()
        with FileLock(paths.lock):
            db=connect(paths.db)
            with db:db.execute("INSERT INTO source_health VALUES(?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET checked_at=excluded.checked_at,status=excluded.status,payload=excluded.payload",('gmail-esun',now(),'error','{}'))
            from treasury.v04_cli import publish_current
            publish_current(db,paths);db.close()
    except Exception:pass
raise SystemExit(result)
