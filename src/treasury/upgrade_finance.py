"""Additive migration, rehearsed using backup API; guarded isolated rollback."""
import sqlite3,json,hashlib,os,tempfile
from pathlib import Path
from .paths import SOURCE_ROOT
from .sync_core import LedgerError,now

def signature(db):
    result={}
    for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_migrations'"):
        rows=db.execute('SELECT * FROM "'+name.replace('"','""')+'" ORDER BY rowid').fetchall()
        result[name]=hashlib.sha256(repr([tuple(r) for r in rows]).encode()).hexdigest()
    return result

def migrate(db,backup_path):
    if db.execute('PRAGMA user_version').fetchone()[0]!=4:raise LedgerError('upgrade_requires_v4')
    backup_path=Path(backup_path)
    if backup_path.exists():raise LedgerError('backup_destination_exists')
    backup_path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd=os.open(str(backup_path),os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600);os.close(fd)
    saved=sqlite3.connect(str(backup_path));db.backup(saved);saved.close()
    sql=(SOURCE_ROOT/'migrations/005_email_finance.sql').read_text()
    clone=sqlite3.connect(':memory:');db.backup(clone);before=signature(clone)
    try:
        clone.executescript(sql)
        after=signature(clone)
        if any(after[k]!=v for k,v in before.items()) or clone.execute('PRAGMA foreign_key_check').fetchall() or clone.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise LedgerError('migration_validation_failed')
    finally:clone.close()
    # Additive DDL in one transaction avoids replacing a live SQLite inode.
    try:db.executescript('BEGIN IMMEDIATE;\n'+sql+'\nCOMMIT;')
    except BaseException:db.rollback();raise
    return dict(schema=5,backup=str(backup_path),original_tables_unchanged=True)

def rollback(bundle,destination):
    source=Path(bundle);dest=Path(destination)
    if dest.exists():raise LedgerError('rollback_requires_empty_isolated_destination')
    src=sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        if src.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise LedgerError('backup_integrity_failed')
        fd=os.open(str(dest),os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600);os.close(fd)
        out=sqlite3.connect(str(dest));src.backup(out)
        assert signature(src)==signature(out);out.close()
    finally:src.close()
    return dict(restored=True,isolated=True)
