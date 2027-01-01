#!/usr/bin/env python3
"""Publish all-custodian portfolio quotes; ledger quantities remain authoritative."""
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
from treasury.sync_core import FileLock, ensure_account, LedgerError
from treasury.storage import connect
from treasury.portfolio import build_report
from treasury.unified import market_symbols, build_unified
from treasury.receiver import ingest_fill, reconcile_current
from datetime import date, timedelta


def update_trades(paths, account, broker, data, on):
    if not account:
        return {'status': 'account_mapping_required'}
    with FileLock(paths.lock):
        db = connect(paths.db)
        try:
            config = db.execute('SELECT * FROM account_policies WHERE account_id=?', (account,)).fetchone()
            if not config or not config['baseline_confirmed']:
                raise LedgerError('confirmed_opening_required')
            ensure_account(db, account, 'fubon', '富邦證券', broker.identity_hash)
            start = max(date.fromisoformat(config['start_day']), date.fromisoformat(on)-timedelta(days=6))
            booked, pending, queried = 0, 0, 0
            # Verify query permission even before cutover; ingest_fill excludes
            # those opening-day executions, already represented by the baseline.
            for row in broker.history(min(start, date.fromisoformat(on)), date.fromisoformat(on)):
                queried += 1
                try:
                    result = ingest_fill(db, account, row, 'polling')
                    booked += int(result.get('booked', False))
                except LedgerError as exc:
                    if exc.category not in ('sale_lot_mapping_required', 'sale_quantity_exceeds_confirmed_lots', 'ambiguous_instrument_requires_mapping'):
                        raise
                    pending += 1
            # Retain the existing reconciliation machinery without flooding identical reviews.
            rows = data['holdings']
            if all(r['quantity_verified'] for r in rows):
                current = {r['symbol']:int(r['quantity']) for r in rows}
                from treasury.model import positions, get
                expected = {}
                for (aid, lot), p in positions(db, on).items():
                    if aid == account:
                        instrument = get(db, 'instruments', 'instrument_id', get(db, 'lots', 'lot_id', lot)['instrument_id'])
                        expected[instrument['symbol']] = expected.get(instrument['symbol'], 0) + int(p['quantity'])
                differences = {s:expected.get(s,0)-current.get(s,0) for s in expected.keys()|current.keys() if expected.get(s,0)!=current.get(s,0)}
                previous = {r['symbol']:r['difference'] for r in db.execute("SELECT symbol,difference FROM reconciliation WHERE account_id=? AND basis='event_ledger_cutover' AND status='pending'", (account,))}
                if differences != previous:
                    with db: db.execute("UPDATE reconciliation SET status='resolved' WHERE account_id=? AND basis='event_ledger_cutover' AND status='pending'", (account,))
                    reconcile_current(db, account, [{'symbol':s,'shares':q} for s,q in current.items()], on)
            return {'status':'active', 'cutover':config['start_day'], 'queried':queried, 'booked':booked, 'pending':pending}
        finally:
            db.close()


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
    p = export_root(paths, 'all') / 'portfolio.json'
    if p.exists():
        check_path(p, False)
        portfolio = json.loads(p.read_text())
        portfolio.update(status='error', error=category)
        portfolio['report']['analytics']['unified']['status'] = 'error'
        atomic_json(paths, 'all', 'portfolio.json', portfolio)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--credentials-dir', type=Path, required=True)
    parser.add_argument('--data-dir')
    parser.add_argument('--account', help='Confirmed Fubon ledger account; enables deduplicated fill updates')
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
                    from adapters.fubon_ticks import MarketTicks
                    from treasury.market_capture import Recorder
                    ticks=MarketTicks(broker._sdk.marketdata.websocket_client.stock)
                    recorder=Recorder(paths)
                    last_market_status=0;recorder_error=None
                    while True:
                        on = datetime.now(TW).date().isoformat()
                        db = connect(paths.db, readonly=True)
                        try:
                            book = build_report(db, on, scope='all')
                            from treasury.trust_market import requested_symbols
                            symbols = market_symbols(book) | requested_symbols(db,on)
                        finally:
                            db.close()
                        try:ticks.subscribe(symbols)
                        except BrokerError:pass
                        data = broker.snapshot(pause=lambda: time.sleep(.25), symbols=symbols)
                        data['next_check_seconds'] = interval(datetime.now(TW))
                        try:
                            data['trade_sync'] = update_trades(paths, args.account, broker, data, on)
                        except (BrokerError, LedgerError) as exc:
                            data['trade_sync'] = {'status':'deferred' if exc.category=='already_running' else 'error', 'reason':exc.category}
                            if exc.category=='already_running':data['next_check_seconds']=60
                        try:
                            rows = broker.settlements()
                            with FileLock(paths.lock):
                                settlement_db = connect(paths.db)
                                try:
                                    from treasury.settlements import capture
                                    added = capture(settlement_db, args.account, rows, data['as_of'])
                                finally: settlement_db.close()
                            data['settlement_sync'] = {'status':'ok','revisions':added,'checked_at':data['as_of'],
                                                       'returned_amount_rows':sum(r.get('total_settlement_amount') is not None for r in rows)}
                        except (BrokerError, LedgerError) as exc:
                            data['settlement_sync'] = {'status':'error','reason':exc.category}
                        db = connect(paths.db, readonly=True)
                        try:
                            db.execute('BEGIN')
                            portfolio = build_unified(db, data, on)
                        finally:
                            db.close()
                        try:
                            with FileLock(paths.lock):
                                observation_db = connect(paths.db)
                                try:
                                    from treasury.observations import capture as capture_observation, daily as observed_daily
                                    observation_status = capture_observation(observation_db,portfolio)
                                    portfolio['report']['analytics']['observed_daily']=observed_daily(observation_db,'all',on)
                                finally: observation_db.close()
                            portfolio['observation_sync']={'status':observation_status}
                        except LedgerError as exc:
                            portfolio['observation_sync']={'status':'deferred','reason':exc.category}
                        atomic_json(paths, 'all', 'portfolio.json', portfolio)
                        atomic_json(paths, 'all', 'broker.json', data)
                        if not args.watch:
                            print(json.dumps({'status': 'ok', 'holdings': len(data['holdings']),
                                              'unpriced': data['unpriced_count']}))
                            return 0
                        try:recorder.refresh(portfolio);recorder_error=None
                        except LedgerError as exc:recorder_error=exc.category
                        deadline=time.monotonic()+data['next_check_seconds']
                        while time.monotonic()<deadline:
                            try:
                                ticks.keepalive()
                                recorder.pump(ticks.drain(),ticks.healthy())
                                capture_status={'status':'error' if recorder_error else 'ok' if ticks.healthy() else 'connecting','reason':recorder_error,'session':'regular' if '09:00'<=datetime.now(TW).strftime('%H:%M')<='13:30' else 'closed','checked_at':datetime.now(TW).isoformat(),'connected':ticks.healthy(),'subscribed':len(ticks.confirmed),'requested':len(ticks.symbols),'overflow':ticks.overflow}
                            except Exception:
                                capture_status={'status':'error','reason':'minute_capture_unavailable','checked_at':datetime.now(TW).isoformat()}
                            if time.monotonic()-last_market_status>=15:
                                status_file=paths.state/'market-status.json'
                                status_temp=status_file.with_suffix('.tmp');status_temp.write_text(json.dumps(capture_status));status_temp.chmod(0o600);os.replace(status_temp,status_file);last_market_status=time.monotonic()
                            if not ticks.healthy():
                                try:ticks.subscribe(symbols)
                                except BrokerError:pass
                            if interval(datetime.now(TW))<data['next_check_seconds']:break
                            time.sleep(1)
            except Exception as exc:
                category = exc.category if isinstance(exc, BrokerError) else 'query_unavailable'
                publish_failure(paths, category)
                print(json.dumps({'status': 'error', 'category': category}), flush=True)
                if not args.watch:
                    return 1
            finally:
                if 'ticks' in locals():ticks.close()
                if 'recorder' in locals():recorder.close()
                os.chdir(previous)
                shutil.rmtree(scratch, ignore_errors=True)
            time.sleep(60)


if __name__ == '__main__':
    raise SystemExit(main())
