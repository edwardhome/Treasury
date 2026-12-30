"""Minimal, query-only Fubon adapter. Importing this module never loads the SDK.

Only normalized accounting fields leave this boundary. SDK exception text and
login responses must never be logged, serialized, or included in an exception.
"""
import contextlib
import hashlib
import hmac
import os
import re
import stat
import threading
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path


TW = timezone(timedelta(hours=8))
_MISSING = object()
_SDK_OUTPUT_LOCK = threading.RLock()
_CATEGORY = re.compile(r"^[a-z_]{1,64}$")


class BrokerError(Exception):
    """Safe machine-readable error; the original SDK message is discarded."""

    def __init__(self, category, retryable=False):
        self.category = category if _CATEGORY.fullmatch(category) else "broker_failure"
        self.retryable = bool(retryable)
        super().__init__(self.category)


def _get(row, name, default=_MISSING):
    try:
        value = row.get(name, _MISSING) if isinstance(row, dict) else getattr(row, name, _MISSING)
    except Exception:
        raise BrokerError("response_schema") from None
    if value is _MISSING:
        if default is not _MISSING:
            return default
        raise BrokerError("response_schema")
    return value


def _identifier(value):
    if not isinstance(value, str) or not value or value != value.strip():
        raise BrokerError("response_identity")
    if len(value) > 128 or any(ord(char) < 32 for char in value):
        raise BrokerError("response_identity")
    return value


def _number(value, positive=False, integer=False):
    try:
        if isinstance(value, bool):
            raise ValueError()
        number = Decimal(str(value))
        if not number.is_finite() or number < 0 or (positive and number <= 0):
            raise ValueError()
        if integer and number != number.to_integral_value():
            raise ValueError()
        return int(number) if integer else format(number, "f")
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        raise BrokerError("response_number") from None


def _day(value):
    try:
        if not isinstance(value, str):
            raise ValueError()
        return datetime.strptime(value.replace("/", "").replace("-", ""), "%Y%m%d").date().isoformat()
    except (ValueError, TypeError):
        raise BrokerError("response_date") from None


def _enum(value):
    return str(value).split(".")[-1]


def _symbol(value):
    value = _identifier(value)
    if not re.fullmatch(r"[A-Za-z0-9]{2,12}", value):
        raise BrokerError("response_symbol")
    return value


def _private_stat(path, directory=False):
    """Reject links, shared permissions and files owned by a different user."""
    try:
        info = path.lstat()
        expected = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
        expected_mode = 0o700 if directory else 0o600
        if not expected or stat.S_IMODE(info.st_mode) != expected_mode or info.st_uid != os.geteuid():
            raise BrokerError("credential_permissions")
        return info
    except BrokerError:
        raise
    except OSError:
        raise BrokerError("credentials_missing") from None


def _read_private(path, optional=False):
    if optional and not path.exists():
        return None
    _private_stat(path)
    descriptor = None
    try:
        descriptor = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.geteuid() or info.st_size > 32768):
            raise BrokerError("credential_permissions")
        with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
            descriptor = None
            value = stream.read(32769).rstrip("\r\n")
        if not value or "\x00" in value or "\n" in value or "\r" in value:
            raise BrokerError("credential_format")
        return value
    except BrokerError:
        raise
    except (OSError, UnicodeError):
        raise BrokerError("credentials_missing") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


@contextlib.contextmanager
def _quiet_sdk():
    """Mute native and Python stdout/stderr while SDK handles sensitive data.

    This does not intercept arbitrary vendor file logging. The deployment run
    directory must therefore remain private and vendor files need review before
    unattended authorization. Calls are serialized because dup2 is process-wide.
    """
    with _SDK_OUTPUT_LOCK:
        saved = []
        with open(os.devnull, "w") as sink:
            try:
                for number in (1, 2):
                    saved.append((number, os.dup(number)))
                    os.dup2(sink.fileno(), number)
                with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                    yield
            finally:
                for number, backup in saved:
                    os.dup2(backup, number)
                    os.close(backup)


def _call(callback, *args):
    try:
        with _quiet_sdk():
            return callback(*args)
    except (TimeoutError, ConnectionError):
        raise BrokerError("transport_temporary", retryable=True) from None
    except BrokerError:
        raise
    except Exception:
        raise BrokerError("sdk_failure") from None


def _data(result):
    if _get(result, "is_success") is not True:
        # Message fields can contain accounts, IDs or credentials: never read.
        raise BrokerError("permission_or_query_failure")
    rows = _get(result, "data")
    if not isinstance(rows, (list, tuple)):
        raise BrokerError("response_schema")
    return rows


class FubonBroker:
    """Explicitly enabled session with fixed query-only SDK operations.

    QUERY_ONLY_CONFIRMED is a human attestation, not proof from the broker.
    Actual server-side permission separation remains part of A11 acceptance.
    """

    def __init__(self, credential_dir, sdk_factory=None, allow_live=False):
        self._credential_dir = Path(credential_dir)
        self._factory = sdk_factory
        self._allow_live = allow_live is True
        self._sdk = None
        self._account = None
        self._account_number = None
        self._branch = None
        self._inventory_qty_mode = None
        self.identity_hash = None

    def __enter__(self):
        if not self._allow_live:
            raise BrokerError("live_queries_disabled")
        if self._sdk is not None:
            raise BrokerError("session_already_open")
        _private_stat(self._credential_dir, directory=True)
        confirmed = _read_private(self._credential_dir / "QUERY_ONLY_CONFIRMED")
        if confirmed != "accounting-and-history-only":
            raise BrokerError("query_permissions_unverified")
        values = {key: _read_private(self._credential_dir / key) for key in (
            "FB_ID", "FB_KEY", "FB_CERT", "FB_PASS", "FB_ACCOUNT", "FB_BRANCH", "IDENTITY_SALT")}
        certificate = Path(values["FB_CERT"])
        if not certificate.is_absolute():
            raise BrokerError("credential_format")
        _private_stat(certificate)
        if len(values["IDENTITY_SALT"].encode("utf-8")) < 32:
            raise BrokerError("identity_salt_too_short")
        self._inventory_qty_mode = _read_private(self._credential_dir / "INVENTORY_QTY_MODE", optional=True)
        if self._inventory_qty_mode not in (None, "top-level-includes-odd"):
            raise BrokerError("inventory_qty_mode_invalid")
        self._account_number = _identifier(values["FB_ACCOUNT"])
        self._branch = _identifier(values["FB_BRANCH"])
        identity = "fubon\x00{}\x00{}".format(self._branch, self._account_number)
        self.identity_hash = hmac.new(values["IDENTITY_SALT"].encode("utf-8"),
                                      identity.encode("utf-8"), hashlib.sha256).hexdigest()
        try:
            factory = self._factory
            if factory is None:
                try:
                    with _quiet_sdk():
                        from fubon_neo.sdk import FubonSDK
                    factory = FubonSDK
                except Exception:
                    raise BrokerError("sdk_unavailable") from None
            self._sdk = _call(factory)
            rows = _data(_call(self._sdk.apikey_login, values["FB_ID"], values["FB_KEY"],
                               str(certificate), values["FB_PASS"]))
            matches = [row for row in rows if _get(row, "branch_no") == self._branch
                       and _get(row, "account") == self._account_number]
            if len(matches) != 1:
                raise BrokerError("account_selection_failed")
            selected = matches[0]
            if _get(selected, "account_type", "stock") != "stock":
                raise BrokerError("account_type_unsupported")
            self._account = selected
            return self
        except Exception:
            self.close()
            raise
        finally:
            values.clear()

    def __exit__(self, exc_type, exc, traceback):
        failure = self.close()
        if failure and exc_type is None:
            raise BrokerError(failure)
        return False

    def close(self):
        sdk, self._sdk = self._sdk, None
        self._account = None
        self._account_number = None
        self._branch = None
        if sdk is not None:
            try:
                _call(sdk.logout)
            except Exception:
                return "logout_failed"
        return None

    def _owned(self, row):
        if self._sdk is None or self._account is None:
            raise BrokerError("session_not_open")
        for key, expected in (("branch_no", self._branch), ("account", self._account_number)):
            actual = _get(row, key, None)
            if actual is not None and actual != expected:
                raise BrokerError("row_account_mismatch")

    def _ready(self):
        if self._sdk is None or self._account is None:
            raise BrokerError("session_not_open")

    def settlements(self):
        """Broker settlement estimates only; never evidence of a bank receipt."""
        self._ready()
        result = _call(self._sdk.accounting.query_settlement, self._account, "3d")
        if _get(result, "is_success") is not True:
            raise BrokerError("settlement_query_failed")
        data = _get(result, "data")
        owner = _get(data, "account")
        if not _get(owner, "branch_no") or not _get(owner, "account"):
            raise BrokerError("settlement_account_missing")
        self._owned(owner)
        rows = _get(data, "details")
        if not isinstance(rows, (list, tuple)) or len(rows)>10:
            raise BrokerError("response_schema")
        fields = ("buy_value","buy_fee","buy_settlement","buy_tax","sell_value",
                  "sell_fee","sell_settlement","sell_tax","total_bs_value","total_fee",
                  "total_tax","total_settlement_amount")
        normalized=[]
        for row in rows:
            item={"source_date":_day(_get(row,"date")),"due_date":None,
                  "currency":_get(row,"currency",None),"source":"fubon_settlement_query"}
            due=_get(row,"settlement_date",None)
            if due is not None:item["due_date"]=_day(due)
            if item["currency"] is not None:
                item["currency"]=_enum(item["currency"])
                if not re.fullmatch(r"[A-Z]{3}",item["currency"]):raise BrokerError("response_currency")
            for key in fields:
                value=_get(row,key,None)
                if value is None:item[key]=None;continue
                try:
                    n=Decimal(str(value))
                    if isinstance(value,bool) or not n.is_finite():raise ValueError()
                    item[key]=format(n,"f")
                except (InvalidOperation,ValueError):raise BrokerError("response_number") from None
            normalized.append(item)
        return normalized

    def history(self, start, end):
        self._ready()
        today = datetime.now(TW).date()
        if (type(start) is not date or type(end) is not date or not start <= end <= today
                or (end - start).days >= 30):
            raise BrokerError("history_window_invalid")
        rows = _data(_call(self._sdk.stock.filled_history, self._account,
                           start.strftime("%Y%m%d"), end.strftime("%Y%m%d")))
        normalized = []
        for row in rows:
            self._owned(row)
            if _enum(_get(row, "order_type")) != "Stock":
                raise BrokerError("position_kind_unsupported")
            day = _day(_get(row, "date"))
            if not start.isoformat() <= day <= end.isoformat():
                raise BrokerError("history_out_of_range")
            side = {"Buy": "B", "Sell": "S"}.get(_enum(_get(row, "buy_sell")))
            if side is None:
                raise BrokerError("response_side")
            normalized.append({
                "day": day, "symbol": _symbol(_get(row, "stock_no")), "side": side,
                "order_no": _identifier(_get(row, "order_no")),
                "filled_no": _identifier(_get(row, "filled_no")),
                "shares": _number(_get(row, "filled_qty"), positive=True, integer=True),
                "price": _number(_get(row, "filled_price"), positive=True),
                # These fields are absent from the documented FilledData contract.
                "fee": None, "tax": None, "net": None, "source": "fubon_sdk",
            })
        return normalized

    def history_evidence(self, start, end):
        """Read all supported account trade types for archival evidence, never booking."""
        self._ready()
        if (type(start) is not date or type(end) is not date or not start <= end <= datetime.now(TW).date()
                or (end-start).days >= 30):raise BrokerError('history_window_invalid')
        result=[]
        for row in _data(_call(self._sdk.stock.filled_history,self._account,start.strftime('%Y%m%d'),end.strftime('%Y%m%d'))):
            self._owned(row)
            on=_day(_get(row,'date'))
            if not start.isoformat()<=on<=end.isoformat():raise BrokerError('history_out_of_range')
            side={'Buy':'B','Sell':'S'}.get(_enum(_get(row,'buy_sell')))
            if side is None:raise BrokerError('response_side')
            result.append(dict(day=on,symbol=_symbol(_get(row,'stock_no')),side=side,
                order_no=_identifier(_get(row,'order_no')),filled_no=_identifier(_get(row,'filled_no')),
                shares=_number(_get(row,'filled_qty'),positive=True,integer=True),price=_number(_get(row,'filled_price'),positive=True),
                order_type=_enum(_get(row,'order_type')),fee=None,tax=None,net=None,source='fubon_sdk'))
        return result

    def holdings(self):
        self._ready()
        rows = _data(_call(self._sdk.accounting.inventories, self._account))
        normalized = []
        today = datetime.now(TW).date().isoformat()
        for row in rows:
            self._owned(row)
            if _enum(_get(row, "order_type")) != "Stock":
                raise BrokerError("position_kind_unsupported")
            odd = _get(row, "odd", None)
            if odd is not None:
                odd_qty = _number(_get(odd, "today_qty"), integer=True)
                if odd_qty and self._inventory_qty_mode != "top-level-includes-odd":
                    raise BrokerError("inventory_odd_semantics_unverified")
            day = _day(_get(row, "date"))
            if day > today:
                raise BrokerError("inventory_future_date")
            normalized.append({"symbol": _symbol(_get(row, "stock_no")),
                               "shares": _number(_get(row, "today_qty"), integer=True),
                               "day": day, "kind": "Stock"})
        return normalized
