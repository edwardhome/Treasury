"""Optional FIN/CARD migration: same ledger, backup and rehearse before DDL."""
import sqlite3,os
from pathlib import Path
from .paths import SOURCE_ROOT,check_path
from .upgrade_finance import signature,rollback as restore_backup
from .sync_core import LedgerError

def migrate(db,backup):
    version=db.execute('PRAGMA user_version').fetchone()[0]
    if version==6:return {'schema':6,'changed':False}
    if version!=5:raise LedgerError('fin_requires_schema5')
    backup=Path(backup);check_path(backup,False);check_path(backup.parent,True)
    backup.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd=os.open(str(backup),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600);os.close(fd)
    saved=sqlite3.connect(str(backup));db.backup(saved);saved.close()
    sql=(SOURCE_ROOT/'migrations/006_personal_finance.sql').read_text()
    clone=sqlite3.connect(':memory:');db.backup(clone);before=signature(clone)
    try:
        clone.executescript('BEGIN IMMEDIATE;'+sql+'COMMIT;')
        after=signature(clone)
        if any(after[k]!=v for k,v in before.items()) or clone.execute('PRAGMA foreign_key_check').fetchall() or clone.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise LedgerError('fin_migration_validation')
    finally:clone.close()
    try:db.executescript('BEGIN IMMEDIATE;'+sql+'COMMIT;')
    except BaseException:db.rollback();raise
    return {'schema':6,'changed':True,'existing_tables_unchanged':True}


def rollback(bundle,destination):
    bundle=Path(bundle);destination=Path(destination)
    check_path(bundle,False);check_path(destination,False);check_path(destination.parent,True)
    return restore_backup(bundle,destination)
