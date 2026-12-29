#!/usr/bin/env python3
"""Publish read-only broker holdings/prices. Never opens or writes the ledger."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from adapters.fubon import BrokerError, TW
from adapters.fubon_quotes import FubonQuotes
from datetime import datetime
from treasury.paths import Paths, check_path
from treasury.workflows import atomic_json, export_root
from treasury.sync_core import FileLock


def interval(now):
    return 60 if now.weekday() < 5 and '09:00' <= now.strftime('%H:%M') <= '13:40' else 900


def publish_failure(paths, category):
    p = export_root(paths, 'all') / 'broker.json'
    data = {'scope': 'all', 'holdings': [], 'as_of': None}
    if p.exists():
        check_path(p, False)
        data = json.loads(p.read_text())
    data.update(status='error', error=category, checked_at=datetime.now(TW).isoformat())
    atomic_json(paths, 'all', 'broker.json', data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--credentials-dir', type=Path, required=True)
    parser.add_argument('--data-dir')
    parser.add_argument('--allow-live', action='store_true', required=True)
    parser.add_argument('--watch', action='store_true')
    parser.add_argument('--scheduled', action='store_true', help='Skip a recent successful snapshot')
    args = parser.parse_args()
    os.umask(0o077)
    def stop(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    paths = Paths(args.data_dir).check()
    # Separate lock: this publisher does not touch ledger state.
    with FileLock(paths.state / 'broker-query.lock'):
        if args.scheduled:
            previous_file = export_root(paths, 'all') / 'broker.json'
            if previous_file.exists():
                check_path(previous_file, False)
                previous_data = json.loads(previous_file.read_text())
                previous_at = datetime.fromisoformat(previous_data['as_of']) if previous_data.get('as_of') else None
                age = (datetime.now(TW) - previous_at).total_seconds() if previous_at else None
                if previous_data.get('status') == 'ok' and age is not None and 0 <= age < interval(datetime.now(TW)) - 10:
                    return 0
        while True:
            scratch = Path(tempfile.mkdtemp(prefix='broker-query-', dir=str(paths.runtime)))
            previous = Path.cwd()
            try:
                os.chdir(scratch)
                with FubonQuotes(args.credentials_dir, allow_live=args.allow_live) as broker:
                    broker.start_quotes()
                    while True:
                        data = broker.snapshot(pause=lambda: time.sleep(.25))
                        data['next_check_seconds'] = interval(datetime.now(TW))
                        atomic_json(paths, 'all', 'broker.json', data)
                        if not args.watch:
                            print(json.dumps({'status': 'ok', 'holdings': len(data['holdings']),
                                              'unpriced': data['unpriced_count']}))
                            return 0
                        time.sleep(data['next_check_seconds'])
            except Exception as exc:
                category = exc.category if isinstance(exc, BrokerError) else 'query_unavailable'
                publish_failure(paths, category)
                print(json.dumps({'status': 'error', 'category': category}), flush=True)
                if not args.watch:
                    return 1
            finally:
                os.chdir(previous)
                shutil.rmtree(scratch, ignore_errors=True)
            time.sleep(60)


if __name__ == '__main__':
    raise SystemExit(main())
