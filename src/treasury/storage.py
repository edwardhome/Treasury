"""SQLite storage: explicit initialization; ordinary opens never create a DB."""
import os
import sqlite3
from .paths import SOURCE_ROOT
from .sync_core import LedgerError,SCHEMA,FileLock

VERSION=5

def connect(path,readonly=False):
    if not path.is_file():raise LedgerError('database_missing_run_init_or_restore')
    db=sqlite3.connect(path.as_uri()+('?mode=ro' if readonly else '?mode=rw'),uri=True,timeout=.2)
    db.row_factory=sqlite3.Row;db.execute('PRAGMA foreign_keys=ON')
    if db.execute('PRAGMA user_version').fetchone()[0] not in (5,6):
        db.close();raise LedgerError('explicit_migration_required')
    return db

def apply_v3(db):
    sql=(SOURCE_ROOT/'migrations/003_multi_asset.sql').read_text()
    try:db.executescript('BEGIN IMMEDIATE;\n'+sql+'\nCOMMIT;')
    except BaseException:db.rollback();raise

def initialize(paths):
    paths.create()
    with FileLock(paths.lock):
        if paths.db.exists():raise LedgerError('database_already_exists')
        fd=os.open(str(paths.db),os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600);os.close(fd)
        db=sqlite3.connect(str(paths.db));db.row_factory=sqlite3.Row
        try:
            db.execute('PRAGMA foreign_keys=ON')
            db.executescript('BEGIN IMMEDIATE;\n'+SCHEMA+'\nCOMMIT;')
            apply_v3(db)
            apply_v4(db)
            apply_v5(db)
            with db:db.execute("INSERT INTO sources VALUES('manual','manual','本機手動登錄')")
        except BaseException:
            db.close();paths.db.unlink();raise
        db.close()
    return paths.db

def open_store(paths,readonly=False):
    paths.check(True)
    return connect(paths.db,readonly)


def apply_v4(db):
    sql=(SOURCE_ROOT/"migrations/004_analytics.sql").read_text()
    try:db.executescript("BEGIN IMMEDIATE;\n"+sql+"\nCOMMIT;")
    except BaseException:db.rollback();raise


def apply_v5(db):
    sql=(SOURCE_ROOT/"migrations/005_email_finance.sql").read_text()
    try:db.executescript("BEGIN IMMEDIATE;\n"+sql+"\nCOMMIT;")
    except BaseException:db.rollback();raise
