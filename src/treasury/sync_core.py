"""Treasury v0.2 storage and conservative, query-only synchronization.

All quantities are shares. Monetary values are canonical Decimal strings.
This module has no broker SDK or network dependency.
"""
import contextlib
import fcntl
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

TW = timezone(timedelta(hours=8))
SCHEMA_VERSION = 2


class LedgerError(Exception):
    def __init__(self, category):
        self.category = category
        self.retryable = False
        super().__init__(category)


def now():
    return datetime.now(TW).isoformat(timespec="microseconds")


def decimal_text(value, nullable=False):
    if value in (None, "") and nullable:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise LedgerError("invalid_decimal") from None
    if not number.is_finite():
        raise LedgerError("invalid_decimal")
    return format(number.normalize(), "f")


def shares(value, signed=False):
    result = Decimal(decimal_text(value))
    if result != result.to_integral_value() or (not signed and result < 0):
        raise LedgerError("invalid_shares")
    return int(result)


def iso_day(value):
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (ValueError, TypeError):
        raise LedgerError("invalid_date") from None


def day_windows(start, end):
    start, end = date.fromisoformat(iso_day(start)), date.fromisoformat(iso_day(end))
    while start <= end:
        last = min(start + timedelta(days=29), end)
        yield start, last
        start = last + timedelta(days=1)


SCHEMA = """
CREATE TABLE accounts (
 account_id TEXT PRIMARY KEY, broker TEXT NOT NULL, alias TEXT NOT NULL,
 identity_hash TEXT, created_at TEXT NOT NULL
);
CREATE TABLE sync_runs (
 run_id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts,
 start_day TEXT NOT NULL, end_day TEXT NOT NULL, status TEXT NOT NULL,
 started_at TEXT NOT NULL, finished_at TEXT, row_count INTEGER NOT NULL DEFAULT 0,
 error_class TEXT, window_plan TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE windows (
 window_id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES sync_runs,
 account_id TEXT NOT NULL REFERENCES accounts, start_day TEXT NOT NULL,
 end_day TEXT NOT NULL, status TEXT NOT NULL, row_count INTEGER NOT NULL DEFAULT 0,
 error_class TEXT, fetched_at TEXT NOT NULL
);
CREATE TABLE fills (
 id INTEGER PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts,
 day TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('B','S')),
 order_no TEXT NOT NULL, filled_no TEXT NOT NULL, shares INTEGER NOT NULL CHECK(shares > 0),
 price TEXT NOT NULL, fee TEXT, tax TEXT, net TEXT, source TEXT NOT NULL,
 run_id TEXT REFERENCES sync_runs, settlement_day TEXT, source_hash TEXT, source_row INTEGER,
 UNIQUE(account_id,day,symbol,side,order_no,filled_no)
);
CREATE TABLE position_snapshots (
 snapshot_id INTEGER PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts,
 broker_day TEXT NOT NULL, fetched_at TEXT NOT NULL, status TEXT NOT NULL,
 reason TEXT NOT NULL, run_id TEXT REFERENCES sync_runs,
 baseline_fill_ids TEXT NOT NULL, baseline_event_ids TEXT NOT NULL
);
CREATE TABLE position_rows (
 snapshot_id INTEGER NOT NULL REFERENCES position_snapshots ON DELETE CASCADE,
 symbol TEXT NOT NULL, kind TEXT NOT NULL, shares INTEGER NOT NULL CHECK(shares >= 0),
 PRIMARY KEY(snapshot_id,symbol,kind)
);
CREATE TABLE ledger_events (
 id INTEGER PRIMARY KEY, event_id TEXT NOT NULL, account_id TEXT NOT NULL REFERENCES accounts,
 day TEXT NOT NULL, symbol TEXT NOT NULL, kind TEXT NOT NULL,
 shares INTEGER NOT NULL, total_cost TEXT, amount TEXT, transfer_id TEXT,
 source TEXT NOT NULL, source_hash TEXT, source_row INTEGER,
 cutoff TEXT NOT NULL DEFAULT 'end_of_day', UNIQUE(account_id,event_id)
);
CREATE TABLE reconciliation (
 id INTEGER PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts, symbol TEXT NOT NULL,
 basis TEXT NOT NULL, expected_shares INTEGER, actual_shares INTEGER, difference INTEGER,
 reason TEXT NOT NULL, status TEXT NOT NULL, snapshot_id INTEGER REFERENCES position_snapshots,
 created_at TEXT NOT NULL
);
CREATE TABLE legacy_quarantine (
 id INTEGER PRIMARY KEY, source_table TEXT NOT NULL, payload TEXT NOT NULL,
 source_path TEXT NOT NULL, imported_at TEXT NOT NULL
);
CREATE INDEX fills_account_day ON fills(account_id,day);
CREATE INDEX windows_account_dates ON windows(account_id,start_day,end_day);
CREATE INDEX snapshots_account ON position_snapshots(account_id,snapshot_id);
CREATE INDEX events_account_day ON ledger_events(account_id,day);
PRAGMA user_version=2;
"""


def open_db(path):
    path = str(path)
    if path != ":memory:":
        parent = Path(path).resolve().parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(str(parent), 0o700)
    db = sqlite3.connect(path, timeout=0.1)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not names:
        try:
            db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")
        except BaseException:
            db.rollback()
            db.close()
            raise
    elif version != SCHEMA_VERSION:
        db.close()
        raise LedgerError("legacy_migration_required" if version == 0 else "unsupported_schema")
    if path != ":memory:":
        os.chmod(path, 0o600)
    return db


def ensure_account(db, account_id, broker, alias, identity_hash=None):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", account_id or ""):
        raise LedgerError("invalid_account_alias")
    if broker not in ("fubon", "esun", "offline") or not isinstance(alias, str) or not alias.strip():
        raise LedgerError("invalid_account")
    old = db.execute("SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone()
    if old:
        if old["broker"] != broker or (old["identity_hash"] and identity_hash and old["identity_hash"] != identity_hash):
            raise LedgerError("account_identity_conflict")
        if identity_hash and not old["identity_hash"]:
            with db:
                db.execute("UPDATE accounts SET identity_hash=? WHERE account_id=?", (identity_hash, account_id))
    else:
        with db:
            db.execute("INSERT INTO accounts(account_id,broker,alias,identity_hash,created_at) VALUES(?,?,?,?,?)", (account_id, broker, alias, identity_hash, now()))
    return account_id


class FileLock:
    """An advisory, nonblocking process lock; no stale PID guessing."""
    def __init__(self, path):
        self.path = Path(path)
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600)
        self.file = os.fdopen(fd, "r+")
        os.chmod(str(self.path), 0o600)
        try:
            fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            self.file = None
            raise LedgerError("already_running") from None
        self.file.seek(0)
        self.file.truncate()
        self.file.write(str(os.getpid()))
        self.file.flush()
        return self

    def __exit__(self, *args):
        if self.file:
            fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
            self.file.close()
            self.file = None


def db_lock(db):
    filename = db.execute("PRAGMA database_list").fetchone()[2]
    return FileLock(filename + ".lock") if filename else contextlib.nullcontext()


def _account(db, account_id):
    result = db.execute("SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone()
    if not result:
        raise LedgerError("unknown_account")
    return result


def gaps(db, account_id):
    """Unresolved queried days; a failed rerun reopens formerly covered days."""
    state = {}
    # Planned-but-unfinished windows remain uncovered after process interruption.
    for run in db.execute("SELECT window_plan FROM sync_runs WHERE account_id=?", (account_id,)):
        for first, last in json.loads(run["window_plan"]):
            day, end = date.fromisoformat(first), date.fromisoformat(last)
            while day <= end:
                state.setdefault(day, False)
                day += timedelta(days=1)
    for row in db.execute("SELECT * FROM windows WHERE account_id=? ORDER BY window_id", (account_id,)):
        first, last = date.fromisoformat(row["start_day"]), date.fromisoformat(row["end_day"])
        while first <= last:
            state[first] = row["status"] == "success"
            first += timedelta(days=1)
    missing = sorted(day for day, covered in state.items() if not covered)
    output = []
    for day in missing:
        if output and day == output[-1][1] + timedelta(days=1):
            output[-1] = (output[-1][0], day)
        else:
            output.append((day, day))
    return output


def plan_windows(db, account_id, start=None, end=None, today=None):
    today = date.fromisoformat(iso_day(today or datetime.now(TW).date()))
    end = date.fromisoformat(iso_day(end or today))
    if end > today:
        raise LedgerError("future_window")
    if start is not None:
        start = date.fromisoformat(iso_day(start))
        if start > end:
            raise LedgerError("invalid_window")
        return list(day_windows(start, end))
    prior = db.execute("SELECT 1 FROM windows WHERE account_id=? LIMIT 1", (account_id,)).fetchone()
    initial = end - timedelta(days=6 if prior else 29)
    requested = set()
    for first, last in gaps(db, account_id) + [(initial, end)]:
        day = first
        while day <= min(last, end):
            requested.add(day)
            day += timedelta(days=1)
    intervals = []
    for day in sorted(requested):
        if intervals and day == intervals[-1][1] + timedelta(days=1):
            intervals[-1] = (intervals[-1][0], day)
        else:
            intervals.append((day, day))
    return [window for first, last in intervals for window in day_windows(first, last)]


def _clean_fill(raw, first, last):
    if not isinstance(raw, dict):
        raise LedgerError("schema_changed")
    required = ("day", "symbol", "side", "order_no", "filled_no", "shares", "price")
    if any(k not in raw for k in required):
        raise LedgerError("schema_changed")
    clean = dict(raw)
    clean["day"] = iso_day(raw["day"])
    if not first.isoformat() <= clean["day"] <= last.isoformat():
        raise LedgerError("out_of_window")
    for field in ("symbol", "order_no", "filled_no"):
        value = raw[field]
        if not isinstance(value, str) or not value.strip():
            raise LedgerError("missing_identity")
        clean[field] = value.strip()
    if raw["side"] not in ("B", "S"):
        raise LedgerError("schema_changed")
    clean["shares"] = shares(raw["shares"])
    clean["price"] = decimal_text(raw["price"])
    if clean["shares"] == 0 or Decimal(clean["price"]) <= 0:
        raise LedgerError("invalid_fill")
    for field in ("fee", "tax", "net"):
        clean[field] = decimal_text(raw.get(field), nullable=True)
        if field != "net" and clean[field] is not None and Decimal(clean[field]) < 0:
            raise LedgerError("invalid_fill")
    clean["settlement_day"] = iso_day(raw["settlement_day"]) if raw.get("settlement_day") else None
    clean["source"] = str(raw.get("source") or "broker")
    return clean


def _fill_key(row):
    return tuple(row[k] for k in ("day", "symbol", "side", "order_no", "filled_no"))


def insert_fill(db, account_id, row, run_id=None):
    """Insert in caller's transaction. Enrich unknown fees; never overwrite facts."""
    _account(db, account_id)
    day = date.fromisoformat(iso_day(row["day"]))
    row = _clean_fill(row, day, day)
    key = (account_id,) + _fill_key(row)
    old = db.execute("SELECT * FROM fills WHERE account_id=? AND day=? AND symbol=? AND side=? AND order_no=? AND filled_no=?", key).fetchone()
    if old:
        for field in ("shares", "price", "fee", "tax", "net", "settlement_day"):
            if old[field] is not None and row.get(field) is not None and old[field] != row[field]:
                raise LedgerError("fill_conflict")
        for field in ("fee", "tax", "net", "settlement_day"):
            if old[field] is None and row.get(field) is not None:
                db.execute("UPDATE fills SET " + field + "=? WHERE id=?", (row[field], old["id"]))
        return False
    columns = ("day", "symbol", "side", "order_no", "filled_no", "shares", "price", "fee", "tax", "net", "source")
    db.execute("INSERT INTO fills(account_id,day,symbol,side,order_no,filled_no,shares,price,fee,tax,net,source,run_id,settlement_day,source_hash,source_row) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (account_id,) + tuple(row.get(k) for k in columns) + (run_id, row.get("settlement_day"), row.get("source_hash"), row.get("source_row")))
    return True


def _category(exc):
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return "timeout" if isinstance(exc, TimeoutError) else "connection_failure"
    if isinstance(exc, PermissionError):
        return "permission_denied"
    category = getattr(exc, "category", "query_failure")
    return category if isinstance(category, str) and re.fullmatch("[a-z_]{1,64}", category) else "query_failure"


def _query(call, retries=2, retry_delay=0.1):
    for attempt in range(retries + 1):
        try:
            return call()
        except Exception as exc:
            transient = isinstance(exc, (TimeoutError, ConnectionError)) or getattr(exc, "retryable", False)
            if not transient or attempt == retries:
                raise
            time.sleep(retry_delay * (2 ** attempt))


def transfer_status(db):
    groups = {}
    for row in db.execute("SELECT * FROM ledger_events WHERE kind IN ('transfer_in','transfer_out') ORDER BY id"):
        groups.setdefault(row["transfer_id"] or "missing:" + str(row["id"]), []).append(row)
    output = []
    for transfer_id, rows in groups.items():
        incoming = [r for r in rows if r["kind"] == "transfer_in"]
        outgoing = [r for r in rows if r["kind"] == "transfer_out"]
        in_qty, out_qty = sum(r["shares"] for r in incoming), sum(r["shares"] for r in outgoing)
        cost_known = all(r["total_cost"] is not None for r in rows)
        in_cost = sum((Decimal(r["total_cost"]) for r in incoming), Decimal(0)) if cost_known else None
        out_cost = sum((Decimal(r["total_cost"]) for r in outgoing), Decimal(0)) if cost_known else None
        symbols = {r["symbol"] for r in rows}
        disjoint = {r["account_id"] for r in incoming}.isdisjoint({r["account_id"] for r in outgoing})
        matched = bool(in_qty and in_qty == out_qty and cost_known and in_cost == out_cost and len(symbols) == 1 and disjoint)
        output.append({"transfer_id": transfer_id, "symbol": next(iter(symbols)) if len(symbols) == 1 else "", "status": "matched" if matched else "in_transit", "in_shares": in_qty, "out_shares": out_qty, "in_cost": decimal_text(in_cost, True), "out_cost": decimal_text(out_cost, True), "reason": "balanced" if matched else "unpaired_or_mismatched"})
    return output


def _event_delta(row, matched):
    if row["kind"] == "transfer_in":
        return row["shares"] if row["transfer_id"] in matched else 0
    if row["kind"] == "transfer_out":
        return -row["shares"] if row["transfer_id"] in matched else 0
    if row["kind"] in ("split", "adjustment"):
        return row["shares"]
    return 0


def expected_positions(db, account_id, as_of=None):
    """Account ledger from per-symbol closing opening balances; no invented past."""
    _account(db, account_id)
    end = iso_day(as_of or datetime.now(TW).date())
    events = list(db.execute("SELECT * FROM ledger_events WHERE account_id=? AND day<=? ORDER BY day,id", (account_id, end)))
    bases = {}
    for row in events:
        if row["kind"] == "opening":
            bases[row["symbol"]] = row
    matched = {r["transfer_id"] for r in transfer_status(db) if r["status"] == "matched"}
    result = {symbol: row["shares"] for symbol, row in bases.items()}
    for row in db.execute("SELECT * FROM fills WHERE account_id=? AND day<=?", (account_id, end)):
        cutoff = bases.get(row["symbol"])
        if cutoff is None or row["day"] > cutoff["day"]:
            result[row["symbol"]] = result.get(row["symbol"], 0) + (row["shares"] if row["side"] == "B" else -row["shares"])
    for row in events:
        cutoff = bases.get(row["symbol"])
        if row["kind"] != "opening" and (cutoff is None or row["day"] > cutoff["day"]):
            result[row["symbol"]] = result.get(row["symbol"], 0) + _event_delta(row, matched)
    return result


def latest_snapshot(db, account_id):
    return db.execute("SELECT * FROM position_snapshots WHERE account_id=? AND status IN ('valid','baseline') ORDER BY snapshot_id DESC LIMIT 1", (account_id,)).fetchone()


def latest_positions(db, account_id):
    snapshot = latest_snapshot(db, account_id)
    if snapshot is None:
        return {}
    return {r["symbol"]: r["shares"] for r in db.execute("SELECT symbol,SUM(shares) shares FROM position_rows WHERE snapshot_id=? GROUP BY symbol", (snapshot["snapshot_id"],))}


def _snapshot_expectation(db, account_id, previous, broker_day):
    baseline = latest_positions(db, account_id)
    known_fills = set(json.loads(previous["baseline_fill_ids"]))
    known_events = set(json.loads(previous["baseline_event_ids"]))
    matched = {r["transfer_id"] for r in transfer_status(db) if r["status"] == "matched"}
    ambiguous = False
    for row in db.execute("SELECT * FROM fills WHERE account_id=? AND day<=?", (account_id, broker_day)):
        if row["id"] in known_fills:
            continue
        if row["day"] < previous["broker_day"]:
            # Earlier fills were already embodied in the broker baseline.
            continue
        if row["day"] == previous["broker_day"]:
            ambiguous = True
        baseline[row["symbol"]] = baseline.get(row["symbol"], 0) + (row["shares"] if row["side"] == "B" else -row["shares"])
    for row in db.execute("SELECT * FROM ledger_events WHERE account_id=? AND day<=?", (account_id, broker_day)):
        if row["id"] in known_events or row["day"] < previous["broker_day"]:
            continue
        if row["day"] == previous["broker_day"]:
            ambiguous = True
        if row["kind"] == "opening":
            ambiguous = True
        baseline[row["symbol"]] = baseline.get(row["symbol"], 0) + _event_delta(row, matched)
    return baseline, ambiguous


def _write_reconciliation(db, account_id, snapshot_id, actual, expected, basis, reason, valid):
    for symbol in sorted(set(actual) | set(expected)):
        want, got = expected.get(symbol, 0), actual.get(symbol, 0)
        db.execute("INSERT INTO reconciliation(account_id,symbol,basis,expected_shares,actual_shares,difference,reason,status,snapshot_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (account_id, symbol, basis, want, got, got - want, reason if got != want or not valid else "matched", "resolved" if valid and got == want else "pending", snapshot_id, now()))
    if not actual and not expected and not valid:
        db.execute("INSERT INTO reconciliation(account_id,symbol,basis,reason,status,snapshot_id,created_at) VALUES(?,?,?,?,?,?,?)", (account_id, "*", basis, reason, "pending", snapshot_id, now()))


def store_snapshot(db, account_id, rows, run_id=None, today=None, history_complete=True):
    """Validate before publishing; rejected candidates remain auditable."""
    _account(db, account_id)
    today = iso_day(today or datetime.now(TW).date())
    if not isinstance(rows, (list, tuple)):
        raise LedgerError("schema_changed")
    actual, data_days = {}, set()
    for row in rows:
        if not isinstance(row, dict) or "symbol" not in row or "shares" not in row:
            raise LedgerError("schema_changed")
        symbol = row["symbol"]
        if not isinstance(symbol, str) or not symbol.strip() or row.get("kind", "Stock") != "Stock":
            raise LedgerError("schema_changed")
        if symbol in actual:
            raise LedgerError("duplicate_inventory")
        actual[symbol] = shares(row["shares"])
        if row.get("day"):
            data_days.add(iso_day(row["day"]))
    if len(data_days) > 1:
        raise LedgerError("mixed_inventory_dates")
    broker_day = next(iter(data_days)) if data_days else today
    if broker_day > today:
        raise LedgerError("future_inventory")
    previous = latest_snapshot(db, account_id)
    status, reason = "valid", "matched"
    if previous:
        expected, ambiguous = _snapshot_expectation(db, account_id, previous, broker_day)
        if broker_day < previous["broker_day"]:
            status, reason = "pending", "stale_inventory"
        elif any(actual.get(s, 0) != expected.get(s, 0) for s in set(actual) | set(expected)):
            status, reason = "pending", "quantity_mismatch"
        elif ambiguous:
            status, reason = "pending", "same_day_cutoff_review"
        elif not history_complete and actual != latest_positions(db, account_id):
            status, reason = "pending", "history_gap"
    else:
        opening = db.execute("SELECT 1 FROM ledger_events WHERE account_id=? AND kind='opening' LIMIT 1", (account_id,)).fetchone()
        expected = expected_positions(db, account_id, broker_day) if opening else dict(actual)
        if opening and any(actual.get(s, 0) != expected.get(s, 0) for s in set(actual) | set(expected)):
            status, reason = "pending", "quantity_mismatch"
        elif not actual and not opening:
            status, reason = "pending", "empty_initial_unverified"
        else:
            status, reason = "baseline", "first_baseline" if not opening else "opening_reconciled"
    fill_ids = [r[0] for r in db.execute("SELECT id FROM fills WHERE account_id=? AND day<=?", (account_id, broker_day))]
    event_ids = [r[0] for r in db.execute("SELECT id FROM ledger_events WHERE account_id=? AND day<=?", (account_id, broker_day))]
    with db:
        cur = db.execute("INSERT INTO position_snapshots(account_id,broker_day,fetched_at,status,reason,run_id,baseline_fill_ids,baseline_event_ids) VALUES(?,?,?,?,?,?,?,?)", (account_id, broker_day, now(), status, reason, run_id, json.dumps(fill_ids), json.dumps(event_ids)))
        snapshot_id = cur.lastrowid
        db.executemany("INSERT INTO position_rows VALUES(?,?,?,?)", [(snapshot_id, symbol, "Stock", count) for symbol, count in actual.items()])
        _write_reconciliation(db, account_id, snapshot_id, actual, expected, "snapshot:" + str(previous["snapshot_id"]) if previous else "opening_or_first_baseline", reason, status in ("valid", "baseline"))
    return {"snapshot_id": snapshot_id, "status": status, "reason": reason}


def sync_account(db, account_id, start=None, end=None, history=None, holdings=None, today=None, retries=2, retry_delay=0.1, already_locked=False):
    _account(db, account_id)
    today = date.fromisoformat(iso_day(today or datetime.now(TW).date()))
    windows = plan_windows(db, account_id, start, end, today)
    if not windows or history is None:
        raise LedgerError("invalid_window")
    with (contextlib.nullcontext() if already_locked else db_lock(db)):
        run_id = uuid.uuid4().hex
        with db:
            db.execute("INSERT INTO sync_runs(run_id,account_id,start_day,end_day,status,started_at,window_plan) VALUES(?,?,?,?,?,?,?)", (run_id, account_id, windows[0][0].isoformat(), windows[-1][1].isoformat(), "running", now(), json.dumps([(a.isoformat(), z.isoformat()) for a, z in windows])))
        total, statuses, snapshot = 0, [], None
        for first, last in windows:
            count = 0
            try:
                raw = _query(lambda: history(first, last), retries, retry_delay)
                if not isinstance(raw, (list, tuple)):
                    raise LedgerError("schema_changed")
                rows = [_clean_fill(r, first, last) for r in raw]
                by_key = {}
                for row in rows:
                    key = _fill_key(row)
                    if key in by_key:
                        raise LedgerError("duplicate_response_identity")
                    by_key[key] = row
                # Manual imports belong to a different provenance until explicitly paired.
                for old in db.execute("SELECT * FROM fills WHERE account_id=? AND day BETWEEN ? AND ? AND source IN ('broker','fubon')", (account_id, first.isoformat(), last.isoformat())):
                    if _fill_key(old) not in by_key:
                        raise LedgerError("history_missing")
                count = len(rows)
                state = "success" if rows else "empty_unverified"
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if rows:
                        db.execute("UPDATE reconciliation SET status='resolved' WHERE account_id=? AND basis=? AND snapshot_id IS NULL", (account_id, first.isoformat() + "/" + last.isoformat()))
                    for row in rows:
                        insert_fill(db, account_id, row, run_id)
                    db.execute("INSERT INTO windows(run_id,account_id,start_day,end_day,status,row_count,error_class,fetched_at) VALUES(?,?,?,?,?,?,?,?)", (run_id, account_id, first.isoformat(), last.isoformat(), state, count, None if rows else "empty_unverified", now()))
                total += count
                statuses.append(state)
            except Exception as exc:
                db.rollback()
                category = _category(exc)
                with db:
                    db.execute("INSERT INTO windows(run_id,account_id,start_day,end_day,status,row_count,error_class,fetched_at) VALUES(?,?,?,?,?,?,?,?)", (run_id, account_id, first.isoformat(), last.isoformat(), "failed", 0, category, now()))
                    db.execute("INSERT INTO reconciliation(account_id,symbol,basis,reason,status,created_at) VALUES(?,?,?,?,?,?)", (account_id, "*", first.isoformat() + "/" + last.isoformat(), category, "pending", now()))
                statuses.append("failed")
        # Historical backfill never fabricates historical or current inventory.
        if holdings is not None and windows[-1][1] == today:
            try:
                raw = _query(holdings, retries, retry_delay)
                snapshot = store_snapshot(db, account_id, raw, run_id, today, all(s == "success" for s in statuses))
                if snapshot["status"] == "pending":
                    statuses.append("pending")
            except Exception as exc:
                category = _category(exc)
                with db:
                    db.execute("INSERT INTO reconciliation(account_id,symbol,basis,reason,status,created_at) VALUES(?,?,?,?,?,?)", (account_id, "*", "current_inventory", category, "pending", now()))
                statuses.append("failed")
        state = "success" if all(s == "success" for s in statuses) else "partial"
        with db:
            db.execute("UPDATE sync_runs SET status=?,finished_at=?,row_count=?,error_class=? WHERE run_id=?", (state, now(), total, None if state == "success" else "unresolved_gaps", run_id))
        return {"run_id": run_id, "status": state, "row_count": total, "windows": len(windows), "snapshot": snapshot, "gaps": [(a.isoformat(), z.isoformat()) for a, z in gaps(db, account_id)]}


def reconcile(db, account_id):
    _account(db, account_id)
    latest = db.execute("SELECT * FROM position_snapshots WHERE account_id=? ORDER BY snapshot_id DESC LIMIT 1", (account_id,)).fetchone()
    if latest is None:
        return [{"account_id": account_id, "symbol": "*", "status": "pending", "reason": "no_trusted_snapshot"}]
    current_gaps = gaps(db, account_id)
    output = []
    for row in db.execute("SELECT * FROM reconciliation WHERE account_id=? AND (snapshot_id=? OR (snapshot_id IS NULL AND status='pending')) ORDER BY id", (account_id, latest["snapshot_id"])):
        if row["snapshot_id"] is None:
            if row["basis"] == "current_inventory":
                if row["created_at"] < latest["fetched_at"]:
                    continue
            elif "/" in row["basis"]:
                first, last = [date.fromisoformat(v) for v in row["basis"].split("/", 1)]
                if not any(a <= last and z >= first for a, z in current_gaps):
                    continue
        output.append(dict(row))
    return output


def backup_database(db, destination):
    target = Path(destination)
    if target.exists():
        raise LedgerError("backup_destination_exists")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(str(target.parent), 0o700)
    backup = sqlite3.connect(str(target))
    try:
        db.backup(backup)
        if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise LedgerError("backup_integrity_failed")
        if backup.execute("PRAGMA foreign_key_check").fetchall():
            raise LedgerError("backup_foreign_keys_failed")
    finally:
        backup.close()
        if target.exists():
            os.chmod(str(target), 0o600)
    return str(target)


def restore_database(source, destination):
    if Path(destination).exists():
        raise LedgerError("restore_destination_exists")
    source_db = sqlite3.connect("file:" + str(Path(source).resolve()) + "?mode=ro", uri=True)
    try:
        if source_db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise LedgerError("backup_integrity_failed")
        return backup_database(source_db, destination)
    finally:
        source_db.close()


def migrate_legacy(source, destination, backup_path):
    """Preserve original; rehearse copy and quarantine unmappable broker rows."""
    if Path(destination).exists() or Path(backup_path).exists():
        raise LedgerError("migration_destination_exists")
    old = sqlite3.connect("file:" + str(Path(source).resolve()) + "?mode=ro", uri=True)
    old.row_factory = sqlite3.Row
    try:
        names = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        columns = {r[1] for r in old.execute("PRAGMA table_info(fills)")}
        if not {"fills", "positions", "runs"}.issubset(names) or "broker" not in columns or "account_id" in columns:
            raise LedgerError("not_legacy_schema")
        backup_database(old, backup_path)
        check = sqlite3.connect(str(backup_path))
        try:
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise LedgerError("backup_integrity_failed")
        finally:
            check.close()
        new = open_db(destination)
        try:
            with new:
                for table in ("fills", "positions", "runs"):
                    for row in old.execute("SELECT * FROM " + table):
                        new.execute("INSERT INTO legacy_quarantine(source_table,payload,source_path,imported_at) VALUES(?,?,?,?)", (table, json.dumps(dict(row), ensure_ascii=False), Path(source).name, now()))
            count = new.execute("SELECT COUNT(*) FROM legacy_quarantine").fetchone()[0]
            if new.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise LedgerError("migration_integrity_failed")
        finally:
            new.close()
        return {"status": "quarantined", "rows": count, "accounts_created": 0}
    finally:
        old.close()


def coverage_gaps(db, account_id):
    return [{"start_day": a.isoformat(), "end_day": z.isoformat(), "status": "unresolved", "reason": "query_unverified"} for a, z in gaps(db, account_id)]
