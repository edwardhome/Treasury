"""Offline review-store verification and consistent copy into an isolated path.

Usage: python -m treasury.reconciliation_store verify /private/backup.sqlite3
       python -m treasury.reconciliation_store copy SOURCE NEW_DESTINATION
Existing destinations are never overwritten. No formal journal is accessed.
"""
import argparse
import json
import os
import sqlite3
from pathlib import Path
from .paths import check_path


def verify(path):
    path=Path(path).expanduser()
    check_path(path,False)
    if path.is_symlink() or not path.is_file():raise ValueError('regular_private_file_required')
    db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('integrity_check_failed')
        if db.execute('PRAGMA user_version').fetchone()[0]not in (1,2):raise ValueError('unsupported_version')
        from .account_reconciliation import read
        state=read(None,db)
        return dict(version=state['version'],accounts=len(state['accounts']),versions=len(state['versions']),integrity='ok')
    finally:db.close()


def copy_store(source,destination):
    source,destination=Path(source).expanduser(),Path(destination).expanduser()
    before=verify(source)
    check_path(destination,False);check_path(destination.parent,True)
    if not destination.parent.is_dir() or destination.exists() or destination.is_symlink():raise ValueError('new_private_destination_required')
    os.close(os.open(str(destination),os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
    src=sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True);dst=sqlite3.connect(str(destination))
    try:src.backup(dst)
    finally:dst.close();src.close()
    after=verify(destination)
    if after!=before:raise ValueError('copy_verification_failed')
    return after


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['verify','copy']);p.add_argument('source');p.add_argument('destination',nargs='?');a=p.parse_args()
    try:
        if a.action=='copy' and not a.destination:p.error('copy requires a new destination')
        print(json.dumps(verify(a.source) if a.action=='verify' else copy_store(a.source,a.destination)))
    except (OSError,sqlite3.Error,ValueError) as e:
        p.exit(1,'Review-store verification/copy failed; source was not modified.\n')

if __name__=='__main__':main()
