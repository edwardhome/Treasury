#!/usr/bin/env python3
"""Read-only source -> private SQLite backup -> isolated migration/restore rehearsal."""
import argparse,json,os,sqlite3,sys,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT/'src'),str(ROOT)]
from treasury.fin_migrate import migrate,rollback,signature
from treasury.fin_report import scoped

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--source',type=Path,required=True);args=parser.parse_args()
    os.umask(0o077)
    source=args.source.expanduser().resolve(strict=True)
    original=sqlite3.connect(source.as_uri()+'?mode=ro',uri=True);original.row_factory=sqlite3.Row
    with tempfile.TemporaryDirectory(prefix='treasury-fin02-restore-') as tmp:
        root=Path(tmp);copied=root/'before.sqlite3';clone=sqlite3.connect(str(copied));clone.row_factory=sqlite3.Row
        try:
            original.backup(clone)
            before=signature(clone)
            version=clone.execute('PRAGMA user_version').fetchone()[0]
            migration=migrate(clone,root/'migration-backup.sqlite3')
            after=signature(clone)
            assert all(after[k]==v for k,v in before.items()),'existing table changed'
            assert clone.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
            assert not clone.execute('PRAGMA foreign_key_check').fetchall()
            as_of=clone.execute('SELECT max(event_date) FROM fin_events').fetchone()[0] or '2030-01-01'
            expected=scoped(clone,'all',as_of)
            clone.commit();clone.close();clone=None
            rollback(copied,root/'restored.sqlite3')
            restored=sqlite3.connect(str(root/'restored.sqlite3'));restored.row_factory=sqlite3.Row
            try:
                assert signature(restored)==after
                assert scoped(restored,'all',as_of)==expected
                assert restored.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
            finally:restored.close()
            print(json.dumps(dict(source_readonly=True,source_schema=version,migration_changed=migration['changed'],existing_tables_unchanged=True,integrity='ok',foreign_keys='ok',isolated_restore='PASS',report_equal=True,temporary_copies_removed=True)))
        finally:
            if clone is not None:clone.close()
            original.close()
if __name__=='__main__':main()
