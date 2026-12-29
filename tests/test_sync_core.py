import json
import multiprocessing
import os
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from treasury.sync_core import (FileLock, LedgerError, backup_database, coverage_gaps,
    day_windows, ensure_account, expected_positions, gaps, insert_fill,
    latest_positions, migrate_legacy, open_db, plan_windows, restore_database,
    store_snapshot, sync_account, transfer_status)

DAY = date(2026, 12, 29)


def fill(day=DAY, symbol="0050", count=13, number="01", side="B", price="75.10"):
    return dict(day=day.isoformat(), symbol=symbol, side=side, order_no="000ABC",
                filled_no=number, shares=count, price=price, source="fubon")


def event(db, account, event_id, kind, count, symbol="0050", day="2026-12-27", cost=None, transfer=None):
    with db:
        db.execute("INSERT INTO ledger_events(account_id,event_id,day,symbol,kind,shares,total_cost,transfer_id,source) VALUES(?,?,?,?,?,?,?,?,?)",
                   (account,event_id,day,symbol,kind,count,cost,transfer,"test"))


def attempt_lock(path, connection):
    try:
        with FileLock(path):
            connection.send("acquired")
    except LedgerError as error:
        connection.send(error.category)
    finally:
        connection.close()


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.db = open_db(":memory:")
        ensure_account(self.db, "a", "fubon", "測試甲")

    def tearDown(self):
        self.db.close()

    def sync(self, rows, holdings=None, day=DAY):
        return sync_account(self.db,"a",day,day,lambda a,z: rows,holdings,today=day,retry_delay=0)

    def test_account_isolation_and_binding(self):
        ensure_account(self.db,"b","fubon","測試乙","identity-b")
        self.sync([fill()])
        sync_account(self.db,"b",DAY,DAY,lambda a,z:[fill()],None,today=DAY)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fills").fetchone()[0],2)
        with self.assertRaises(LedgerError):
            ensure_account(self.db,"b","fubon","測試乙","different")

    def test_three_reruns_split_fills_leading_zero_and_decimal(self):
        rows = [fill(number="001"),fill(number="002")]
        for _ in range(3): self.sync(rows)
        result=list(self.db.execute("SELECT symbol,shares,price,fee,tax,net FROM fills"))
        self.assertEqual(len(result),2)
        self.assertTrue(all(r[0]=="0050" for r in result))
        self.assertEqual(sum(Decimal(r[2])*r[1] for r in result),Decimal("1952.60"))
        self.assertTrue(all(r[3] is None and r[4] is None and r[5] is None for r in result))

    def test_conflict_rolls_back_entire_window(self):
        self.sync([fill()])
        result=self.sync([fill(number="02"),fill(price="76")])
        self.assertEqual(result["status"],"partial")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fills").fetchone()[0],1)
        self.assertEqual(self.db.execute("SELECT price FROM fills").fetchone()[0],"75.1")
        self.assertEqual(self.db.execute("SELECT error_class FROM windows ORDER BY window_id DESC").fetchone()[0],"fill_conflict")

    def test_missing_fill_is_not_deleted(self):
        self.sync([fill()])
        self.sync([])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fills").fetchone()[0],1)
        self.assertEqual(self.db.execute("SELECT error_class FROM windows ORDER BY window_id DESC").fetchone()[0],"history_missing")

    def test_missing_identifier_duplicate_and_schema_change(self):
        missing=fill(); del missing["filled_no"]
        for rows in ([missing],[fill(),fill()],None):
            result=self.sync(rows)
            self.assertEqual(result["status"],"partial")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fills").fetchone()[0],0)

    def test_61_days_middle_failure_and_recovery(self):
        first=DAY-timedelta(days=60)
        self.assertEqual([(z-a).days+1 for a,z in day_windows(first,DAY)],[30,30,1])
        middle=first+timedelta(days=30)
        def history(a,z):
            if a==middle: raise PermissionError("secret must never persist")
            return [fill(day=a,number=a.isoformat())]
        result=sync_account(self.db,"a",first,DAY,history,None,today=DAY,retry_delay=0)
        self.assertEqual(result["gaps"],[(middle.isoformat(),(DAY-timedelta(days=1)).isoformat())])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fills").fetchone()[0],2)
        sync_account(self.db,"a",middle,DAY-timedelta(days=1),lambda a,z:[fill(day=a,number=a.isoformat())],None,today=DAY)
        self.assertEqual(gaps(self.db,"a"),[])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fills").fetchone()[0],3)
        allrows=json.dumps([dict(r) for r in self.db.execute("SELECT * FROM windows")])
        self.assertNotIn("secret",allrows)

    def test_empty_not_claimed_covered(self):
        self.sync([])
        self.assertEqual(coverage_gaps(self.db,"a")[0]["start_day"],DAY.isoformat())
        self.assertEqual(self.db.execute("SELECT status FROM windows").fetchone()[0],"empty_unverified")

    def test_default_plan_recent_seven_and_old_gap(self):
        first=DAY-timedelta(days=60)
        sync_account(self.db,"a",first,first,lambda a,z:[],None,today=DAY)
        windows=plan_windows(self.db,"a",today=DAY)
        self.assertEqual(windows[0],(first,first))
        self.assertEqual(windows[-1],(DAY-timedelta(days=6),DAY))
        fresh=open_db(":memory:")
        ensure_account(fresh,"a","fubon","甲")
        self.assertEqual(plan_windows(fresh,"a",today=DAY),[(DAY-timedelta(days=29),DAY)])
        fresh.close()

    def test_future_rejected(self):
        with self.assertRaises(LedgerError):
            plan_windows(self.db,"a",DAY,DAY+timedelta(days=1),today=DAY)

    def test_retry_bounded_and_permission_not_retried(self):
        calls=[]
        def flaky(a,z):
            calls.append(1)
            if len(calls)<3: raise TimeoutError("sensitive")
            return [fill()]
        result=sync_account(self.db,"a",DAY,DAY,flaky,None,today=DAY,retry_delay=0)
        self.assertEqual(len(calls),3)
        self.assertEqual(result["status"],"success")
        calls.clear()
        def denied(a,z):
            calls.append(1); raise PermissionError("sensitive")
        sync_account(self.db,"a",DAY,DAY,denied,None,today=DAY,retry_delay=0)
        self.assertEqual(len(calls),1)

    def test_sdk_sanitized_error_contract(self):
        class SDKError(Exception):
            category="expired_permission"
            retryable=False
        def denied(a,z): raise SDKError("private content")
        sync_account(self.db,"a",DAY,DAY,denied,None,today=DAY,retry_delay=0)
        self.assertEqual(self.db.execute("SELECT error_class FROM windows").fetchone()[0],"expired_permission")

    def test_snapshot_empty_and_missing_symbol_preserve_trusted(self):
        first=store_snapshot(self.db,"a",[{"symbol":"0050","shares":13},{"symbol":"1101","shares":6000}],today=DAY)
        self.assertEqual(first["status"],"baseline")
        empty=store_snapshot(self.db,"a",[],today=DAY)
        missing=store_snapshot(self.db,"a",[{"symbol":"1101","shares":6000}],today=DAY)
        self.assertEqual(empty["status"],"pending")
        self.assertEqual(missing["status"],"pending")
        self.assertEqual(latest_positions(self.db,"a"),{"0050":13,"1101":6000})

    def test_initial_empty_is_unverified(self):
        result=store_snapshot(self.db,"a",[],today=DAY)
        self.assertEqual(result["reason"],"empty_initial_unverified")
        self.assertEqual(latest_positions(self.db,"a"),{})

    def test_liquidation_with_next_day_sell_evidence(self):
        store_snapshot(self.db,"a",[{"symbol":"0050","shares":13}],today=DAY-timedelta(days=1))
        result=self.sync([fill(side="S")],lambda:[])
        self.assertEqual(result["snapshot"]["status"],"valid")
        self.assertEqual(latest_positions(self.db,"a"),{})

    def test_same_day_unknown_cutoff_needs_review(self):
        store_snapshot(self.db,"a",[{"symbol":"0050","shares":13}],today=DAY)
        result=self.sync([fill(side="S")],lambda:[])
        self.assertEqual(result["snapshot"]["reason"],"same_day_cutoff_review")
        self.assertEqual(latest_positions(self.db,"a"),{"0050":13})

    def test_schema_change_and_timeout_holdings_preserve(self):
        store_snapshot(self.db,"a",[{"symbol":"0050","shares":13}],today=DAY)
        for holdings in (lambda:[{"stock_no":"0050"}],lambda:None):
            self.sync([fill()],holdings)
            self.assertEqual(latest_positions(self.db,"a"),{"0050":13})
        calls=[]
        def timeout(): calls.append(1); raise TimeoutError("secret")
        self.sync([fill()],timeout)
        self.assertEqual(len(calls),3)
        self.assertEqual(latest_positions(self.db,"a"),{"0050":13})

    def test_historical_backfill_never_queries_inventory(self):
        def holdings(): self.fail("historical sync queried current holdings")
        sync_account(self.db,"a",DAY-timedelta(days=1),DAY-timedelta(days=1),lambda a,z:[fill(day=a)],holdings,today=DAY)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM position_snapshots").fetchone()[0],0)

    def test_opening_cutoff_and_dividend_not_buy(self):
        event(self.db,"a","open","opening",18000,symbol="1101",day="2026-12-28",cost="360000")
        event(self.db,"a","div","dividend",0,symbol="1101",day="2026-12-29")
        with self.db:
            insert_fill(self.db,"a",fill(day=DAY-timedelta(days=1),symbol="1101",count=18000,number="before"))
            insert_fill(self.db,"a",fill(symbol="1101",count=12000,side="S"))
        self.assertEqual(expected_positions(self.db,"a",DAY)["1101"],6000)

    def test_transfer_pending_then_equal_pair(self):
        ensure_account(self.db,"b","esun","乙")
        event(self.db,"a","open","opening",1237,cost="61850")
        event(self.db,"a","out","transfer_out",1237,day="2026-12-28",cost="61850",transfer="T1")
        self.assertEqual(transfer_status(self.db)[0]["status"],"in_transit")
        self.assertEqual(expected_positions(self.db,"a",DAY)["0050"],1237)
        event(self.db,"b","in","transfer_in",1237,day="2026-12-28",cost="61850",transfer="T1")
        self.assertEqual(transfer_status(self.db)[0]["status"],"matched")
        self.assertEqual(expected_positions(self.db,"a",DAY)["0050"],0)
        self.assertEqual(expected_positions(self.db,"b",DAY)["0050"],1237)

    def test_partial_transfer_remains_pending(self):
        ensure_account(self.db,"b","esun","乙")
        event(self.db,"a","open","opening",1000,cost="10000")
        event(self.db,"a","out","transfer_out",1000,day="2026-12-28",cost="10000",transfer="T1")
        event(self.db,"b","in","transfer_in",500,day="2026-12-28",cost="5000",transfer="T1")
        self.assertEqual(transfer_status(self.db)[0]["status"],"in_transit")
        self.assertEqual(expected_positions(self.db,"a",DAY)["0050"],1000)
        self.assertEqual(expected_positions(self.db,"b",DAY)["0050"],0)

    def test_backup_restore_integrity_and_equal_account_shares(self):
        self.sync([fill()],lambda:[{"symbol":"0050","shares":13}])
        with tempfile.TemporaryDirectory() as root:
            backup=Path(root)/"backup"/"ledger.sqlite"
            restored=Path(root)/"restore"/"ledger.sqlite"
            backup_database(self.db,backup)
            restore_database(backup,restored)
            restored_db=open_db(restored)
            self.assertEqual(restored_db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
            self.assertEqual(restored_db.execute("SELECT COUNT(*) FROM fills").fetchone()[0],1)
            self.assertEqual(latest_positions(restored_db,"a"),latest_positions(self.db,"a"))
            self.assertEqual(os.stat(restored).st_mode & 0o777,0o600)
            self.assertEqual(os.stat(restored.parent).st_mode & 0o777,0o700)
            restored_db.close()
            with self.assertRaises(LedgerError): restore_database(backup,restored)

    def test_concurrent_process_lock(self):
        with tempfile.TemporaryDirectory() as root:
            lock=str(Path(root)/"sync.lock")
            with FileLock(lock):
                context=multiprocessing.get_context("spawn")
                receiver,sender=context.Pipe(False)
                process=context.Process(target=attempt_lock,args=(lock,sender))
                process.start()
                self.assertEqual(receiver.recv(),"already_running")
                process.join(10)
                self.assertEqual(process.exitcode,0)
            with FileLock(lock): pass

    def test_process_interruption_keeps_unstarted_window_gap(self):
        first=DAY-timedelta(days=60)
        middle=first+timedelta(days=30)
        def interrupted(a,z):
            if a==middle: raise KeyboardInterrupt()
            return [fill(day=a,number=a.isoformat())]
        with self.assertRaises(KeyboardInterrupt):
            sync_account(self.db,"a",first,DAY,interrupted,None,today=DAY,retry_delay=0)
        self.assertEqual(gaps(self.db,"a"),[(middle,DAY)])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fills").fetchone()[0],1)
        sync_account(self.db,"a",middle,DAY,lambda a,z:[fill(day=a,number=a.isoformat())],None,today=DAY)
        self.assertEqual(gaps(self.db,"a"),[])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fills").fetchone()[0],3)

    def test_legacy_backup_then_quarantine_not_guessed_accounts(self):
        with tempfile.TemporaryDirectory() as root:
            root=Path(root)
            old=sqlite3.connect(str(root/"old.sqlite"))
            old.executescript("CREATE TABLE fills(broker,day,symbol,side,ref,shares,price); CREATE TABLE positions(broker,symbol,shares); CREATE TABLE runs(broker,first,last,checked,n); INSERT INTO positions VALUES('fubon','0050',13);")
            old.close()
            result=migrate_legacy(root/"old.sqlite",root/"v2.sqlite",root/"backup.sqlite")
            self.assertEqual(result,{"status":"quarantined","rows":1,"accounts_created":0})
            db=open_db(root/"v2.sqlite")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM legacy_quarantine").fetchone()[0],1)
            db.close()
            with self.assertRaises(LedgerError): open_db(root/"old.sqlite")


if __name__=="__main__": unittest.main()
