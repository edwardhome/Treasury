import ast
import contextlib
import io
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace as Obj

from adapters.fubon import BrokerError, FubonBroker


DAY = date(2026, 12, 1)


def result(rows):
    return Obj(is_success=True, data=rows)


def fill(**changes):
    row = dict(date=DAY.isoformat(), branch_no="0001", account="000002",
               order_type="OrderType.Stock", stock_no="0050", buy_sell="BSAction.Buy",
               order_no="O001", filled_no="000001", filled_qty=13, filled_price="75.10")
    row.update(changes)
    return row


def position(**changes):
    row = dict(date=DAY.isoformat(), branch_no="0001", account="000002",
               order_type="OrderType.Stock", stock_no="0050", today_qty=13, tradable_qty=0)
    row.update(changes)
    return row


class FakeSDK:
    """No transaction-capable methods exist on this mock."""

    def __init__(self):
        self.calls = []
        self.accounts = [Obj(branch_no="0001", account="000002", account_type="stock")]
        self.fills = [fill()]
        self.positions = [position()]
        self.error = None
        self.stock = Obj(filled_history=self._history)
        self.accounting = Obj(inventories=self._holdings)

    def apikey_login(self, *args):
        self.calls.append("login")
        return result(self.accounts)

    def _history(self, account, start, end):
        self.calls.append(("history", start, end))
        if self.error:
            raise self.error
        return result(self.fills)

    def _holdings(self, account):
        self.calls.append("holdings")
        return result(self.positions)

    def logout(self):
        self.calls.append("logout")
        return True


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.root.chmod(0o700)
        self.cert = self.root / "fixture.pfx"
        self.write("fixture.pfx", "SYNTHETIC-NOT-A-CERTIFICATE")
        for key, value in {
            "FB_ID": "SYNTHETIC-ID", "FB_KEY": "SYNTHETIC-NOT-A-KEY",
            "FB_CERT": str(self.cert), "FB_PASS": "SYNTHETIC-NOT-A-PASSWORD",
            "FB_ACCOUNT": "000002", "FB_BRANCH": "0001",
            "IDENTITY_SALT": "SYNTHETIC-TEST-SALT-AT-LEAST-32-BYTES",
            "QUERY_ONLY_CONFIRMED": "accounting-and-history-only",
        }.items():
            self.write(key, value)
        self.sdk = FakeSDK()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, content):
        path = self.root / name
        path.write_text(content, encoding="utf-8")
        path.chmod(0o600)

    def broker(self, **kwargs):
        kwargs.setdefault("allow_live", True)
        return FubonBroker(self.root, sdk_factory=lambda: self.sdk, **kwargs)

    def test_settlement_nullable_days_and_signed_net(self):
        self.sdk.accounting.query_settlement=lambda account,range_: result(Obj(account=account,details=[dict(date="2026/12/01",settlement_date="2026/12/03",currency="TWD",total_settlement_amount=-19),dict(date="2026/12/02")]))
        with self.broker() as b:
            rows=b.settlements()
        self.assertEqual(rows[0]['total_settlement_amount'],'-19')
        self.assertIsNone(rows[1]['total_settlement_amount'])
        self.assertNotIn('account',rows[0])

    def test_explicit_live_gate_precedes_credential_read_and_sdk(self):
        with self.assertRaisesRegex(BrokerError, "live_queries_disabled"):
            with self.broker(allow_live=False):
                pass
        self.assertEqual(self.sdk.calls, [])

    def test_missing_credential_fast_failure(self):
        (self.root / "FB_KEY").unlink()
        with self.assertRaisesRegex(BrokerError, "credentials_missing"):
            with self.broker():
                pass
        self.assertEqual(self.sdk.calls, [])

    def test_attestation_required_before_sdk(self):
        self.write("QUERY_ONLY_CONFIRMED", "unverified")
        with self.assertRaisesRegex(BrokerError, "query_permissions_unverified"):
            with self.broker():
                pass
        self.assertEqual(self.sdk.calls, [])

    def test_insecure_credential_permissions_rejected(self):
        (self.root / "FB_KEY").chmod(0o644)
        with self.assertRaisesRegex(BrokerError, "credential_permissions"):
            with self.broker():
                pass
        self.assertEqual(self.sdk.calls, [])

    def test_symlink_credential_rejected(self):
        (self.root / "FB_KEY").unlink()
        (self.root / "FB_KEY").symlink_to(self.root / "FB_PASS")
        with self.assertRaisesRegex(BrokerError, "credential_permissions"):
            with self.broker():
                pass

    def test_account_mismatch_does_not_query(self):
        self.sdk.accounts = [Obj(branch_no="0001", account="000003")]
        with self.assertRaisesRegex(BrokerError, "account_selection_failed"):
            with self.broker():
                pass
        self.assertEqual(self.sdk.calls, ["login", "logout"])

    def test_duplicate_account_match_stops(self):
        self.sdk.accounts *= 2
        with self.assertRaisesRegex(BrokerError, "account_selection_failed"):
            with self.broker():
                pass
        self.assertEqual(self.sdk.calls, ["login", "logout"])

    def test_non_stock_account_stops(self):
        self.sdk.accounts[0].account_type = "future"
        with self.assertRaisesRegex(BrokerError, "account_type_unsupported"):
            with self.broker():
                pass

    def test_leading_zeros_odd_shares_decimal_missing_fees(self):
        with self.broker() as broker:
            row = broker.history(DAY, DAY)[0]
            self.assertEqual((row["symbol"], row["filled_no"], row["shares"], row["price"]),
                             ("0050", "000001", 13, "75.10"))
            self.assertIsNone(row["fee"])
            self.assertIsNone(row["tax"])
            self.assertIsNone(row["net"])
            self.assertEqual(broker.holdings()[0]["shares"], 13)
            self.assertNotIn("account", row)
            self.assertNotIn("branch_no", row)

    def test_stable_protected_identity_changes_by_account(self):
        with self.broker() as broker:
            first = broker.identity_hash
        with self.broker() as broker:
            self.assertEqual(broker.identity_hash, first)
        self.write("FB_ACCOUNT", "000003")
        self.sdk.accounts = [Obj(branch_no="0001", account="000003")]
        with self.broker() as broker:
            self.assertNotEqual(broker.identity_hash, first)
        self.assertEqual(len(first), 64)
        self.assertNotIn("000002", first)

    def test_row_ownership_checked(self):
        for key, value in (("account", "000003"), ("branch_no", "0002"), ("account", 2)):
            with self.subTest(field=key, value=value):
                self.sdk.fills = [fill(**{key: value})]
                with self.broker() as broker:
                    with self.assertRaisesRegex(BrokerError, "row_account_mismatch"):
                        broker.history(DAY, DAY)

    def test_missing_field_and_nonfinite_rejected(self):
        for changes, expected in (({"filled_no": ""}, "response_identity"),
                                  ({"filled_price": "NaN"}, "response_number"),
                                  ({"filled_qty": 1.5}, "response_number"),
                                  ({"filled_qty": True}, "response_number"),
                                  ({"order_type": "Margin"}, "position_kind_unsupported"),
                                  ({"buy_sell": "Unknown"}, "response_side")):
            self.sdk.fills = [fill(**changes)]
            with self.broker() as broker:
                with self.assertRaisesRegex(BrokerError, expected):
                    broker.history(DAY, DAY)
        self.sdk.fills = [fill()]
        del self.sdk.fills[0]["filled_no"]
        with self.broker() as broker:
            with self.assertRaisesRegex(BrokerError, "response_schema"):
                broker.history(DAY, DAY)

    def test_limit_windows_and_reject_returned_out_of_range(self):
        with self.broker() as broker:
            with self.assertRaisesRegex(BrokerError, "history_window_invalid"):
                broker.history(DAY - timedelta(days=30), DAY)
            self.sdk.fills = [fill(date=(DAY - timedelta(days=1)).isoformat())]
            with self.assertRaisesRegex(BrokerError, "history_out_of_range"):
                broker.history(DAY, DAY)

    def test_empty_is_preserved_for_core_validation(self):
        self.sdk.positions = []
        self.sdk.fills = []
        with self.broker() as broker:
            self.assertEqual(broker.holdings(), [])
            self.assertEqual(broker.history(DAY, DAY), [])

    def test_odd_inventory_semantics_fail_closed(self):
        self.sdk.positions = [position(today_qty=1013, odd=Obj(today_qty=13))]
        with self.broker() as broker:
            with self.assertRaisesRegex(BrokerError, "inventory_odd_semantics_unverified"):
                broker.holdings()
        self.write("INVENTORY_QTY_MODE", "top-level-includes-odd")
        with self.broker() as broker:
            self.assertEqual(broker.holdings()[0]["shares"], 1013)

    def test_sdk_errors_do_not_reveal_input_and_retry_is_bounded_by_core(self):
        self.sdk.error = RuntimeError("SYNTHETIC-NOT-A-KEY 000002")
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured), contextlib.redirect_stdout(captured):
            with self.broker() as broker:
                with self.assertRaises(BrokerError) as found:
                    broker.history(DAY, DAY)
        self.assertEqual(str(found.exception), "sdk_failure")
        self.assertFalse(found.exception.retryable)
        self.assertNotIn("SYNTHETIC", captured.getvalue())
        self.sdk.error = TimeoutError("SYNTHETIC-NOT-A-KEY")
        with self.broker() as broker:
            with self.assertRaises(BrokerError) as found:
                broker.history(DAY, DAY)
        self.assertTrue(found.exception.retryable)
        self.assertEqual(str(found.exception), "transport_temporary")

    def test_permission_failure_never_retries_or_reads_message(self):
        class Denied:
            is_success = False

            @property
            def message(self):
                raise AssertionError("sensitive message must not be read")

        self.sdk.stock.filled_history = lambda *args: Denied()
        with self.broker() as broker:
            with self.assertRaises(BrokerError) as found:
                broker.history(DAY, DAY)
        self.assertEqual(str(found.exception), "permission_or_query_failure")
        self.assertFalse(found.exception.retryable)

    def test_logout_on_body_failure_and_no_raw_output(self):
        def noisy(*args):
            print("SYNTHETIC-PRIVATE-LOGIN")
            os.write(2, b"SYNTHETIC-PRIVATE-NATIVE\n")
            return result(self.sdk.accounts)
        self.sdk.apikey_login = noisy
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
            with self.assertRaises(ValueError):
                with self.broker():
                    raise ValueError("safe user code error")
        self.assertEqual(captured.getvalue(), "")
        self.assertEqual(self.sdk.calls[-1], "logout")

    def test_production_adapter_only_uses_allowed_sdk_methods(self):
        import adapters.fubon as module
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        sdk_accesses = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                source = ast.get_source_segment(Path(module.__file__).read_text(encoding="utf-8"), node)
                if source and (source.startswith("self._sdk.") or source.startswith("sdk.")):
                    sdk_accesses.add(source)
        self.assertEqual(sdk_accesses, {"self._sdk.apikey_login", "self._sdk.stock",
                                      "self._sdk.stock.filled_history", "self._sdk.accounting",
                                      "self._sdk.accounting.inventories", "self._sdk.accounting.query_settlement", "sdk.logout"})


if __name__ == "__main__":
    unittest.main()
