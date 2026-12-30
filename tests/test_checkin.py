import copy
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from checkin import BoothLocked, CheckIn, CheckInError, Luma, ScanGate, parse_qr

QR = "https://luma.com/check-in/evt-test?pk=g-test"


class LumaResponseTests(unittest.TestCase):
    def setUp(self):
        self.record = {"id": "gst-1", "approval_status": "approved", "is_ticket_key_invalidated": False,
                       "event_tickets": [{"id": "tkt-1", "is_captured": True, "checked_in_at": None}]}
        self.luma = Luma("evt-test", "test-only-key")
        self.luma.http = Mock()
        self.luma.http.open.side_effect = lambda *args, **kwargs: io.BytesIO(json.dumps(self.record).encode())

    def test_api_accepts_only_explicit_false_invalidation_flag(self):
        self.assertEqual(self.luma.guest("g-test"), self.record)
        for invalid in (True, None, 0, 1, "false", "true", [], {}):
            with self.subTest(flag=invalid):
                self.record["is_ticket_key_invalidated"] = invalid
                with self.assertRaises(CheckInError):
                    self.luma.guest("g-test")

    def test_api_rejects_missing_invalidation_flag(self):
        del self.record["is_ticket_key_invalidated"]
        with self.assertRaises(CheckInError):
            self.luma.guest("g-test")

    def test_invalidated_ticket_cannot_report_another_tickets_attendance_as_duplicate(self):
        self.record["is_ticket_key_invalidated"] = True
        self.record["event_tickets"][0]["checked_in_at"] = "2026-09-16T12:00:00Z"
        writer, signals = Mock(), []
        engine = CheckIn("evt-test", self.luma, writer, lambda state, text: signals.append(state))
        self.assertEqual(engine.scan(QR.replace("g-test", "old-ticket-key")), "error")
        self.assertEqual(signals, ["checking", "error"])
        writer.check_in.assert_not_called()


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.record = {"id": "gst-1", "approval_status": "approved", "event_tickets": [
            {"id": "tkt-1", "is_captured": True, "checked_in_at": None}]}
        self.signals = []
        self.writes = 0
        self.commit = True
        self.timeout = False
        self.engine = CheckIn("evt-test", self, self,
                              lambda state, text: self.signals.append(state),
                              sleep=lambda _: None, attempts=2)

    def guest(self, key):
        return copy.deepcopy(self.record)

    def check_in(self, url):
        self.writes += 1
        if self.commit:
            self.record["event_tickets"][0]["checked_in_at"] = "2026-09-16T12:00:00Z"
        if self.timeout:
            raise TimeoutError()

    def check_session(self, url):
        pass

    def test_preflight_is_read_only_and_reserves_its_ticket(self):
        self.engine.preflight(QR)
        self.assertEqual(self.engine.scan(QR), "error")
        self.assertEqual(self.engine.scan(QR.replace("g-test", "alternate-ticket-key")), "error")
        self.assertEqual(self.writes, 0)
        self.record["event_tickets"][0]["checked_in_at"] = "2026-09-16T12:00:00Z"
        with self.assertRaises(BoothLocked):
            self.engine.preflight(QR)

    def test_expired_browser_session_stops_admission(self):
        self.engine.writer = Mock()
        self.engine.writer.check_in.side_effect = BoothLocked("session expired")
        with self.assertRaises(BoothLocked):
            self.engine.scan(QR)
        self.assertEqual(self.writes, 0)
        self.assertNotIn("success", self.signals)

    def test_expiry_during_submission_reads_back_before_lockout(self):
        writer = Mock()
        writer.check_in.side_effect = self.check_in
        writer.check_session.side_effect = BoothLocked("session expired")
        self.engine.writer = writer
        self.timeout = True
        self.assertEqual(self.engine.scan(QR), "success")
        writer.check_session.assert_not_called()
        self.record["event_tickets"][0]["checked_in_at"] = None
        self.commit = False
        with self.assertRaises(BoothLocked):
            self.engine.scan(QR)
        self.assertEqual(self.writes, 2)  # one attempt per scan; never retry an uncertain write

    def test_api_credentials_and_event_access_fail_closed(self):
        luma = Luma("evt-test", "test")
        luma.http = Mock()
        for status in (401, 403):
            luma.http.open.side_effect = HTTPError("https://public-api.luma.com", status, "denied", {}, None)
            with self.assertRaises(BoothLocked):
                luma.guest("g-test")
            self.assertTrue(luma.http.open.side_effect.closed)

    def test_success_requires_remote_confirmation_and_duplicate_never_writes(self):
        self.assertEqual(self.engine.scan(QR), "success")
        self.assertEqual(self.engine.scan(QR), "duplicate")
        self.assertEqual(self.writes, 1)

    def test_click_without_commit_is_not_success(self):
        self.commit = False
        with self.assertRaises(BoothLocked):
            self.engine.scan(QR)
        self.assertEqual(self.writes, 1)
        self.assertNotIn("success", self.signals)

    def test_readback_failure_locks_without_retrying_the_write(self):
        original_write = self.check_in

        def lose_readback(url):
            original_write(url)
            self.engine.luma = Mock()
            self.engine.luma.guest.side_effect = CheckInError("offline")

        self.engine.writer = Mock()
        self.engine.writer.check_in.side_effect = lose_readback
        with self.assertRaises(BoothLocked):
            self.engine.scan(QR)
        self.assertEqual(self.writes, 1)
        self.assertNotIn("success", self.signals)

    def test_uncertain_click_reads_back_without_second_write(self):
        self.timeout = True
        self.assertEqual(self.engine.scan(QR), "success")
        self.assertEqual(self.writes, 1)

    def test_unapproved_unpaid_and_group_are_never_written(self):
        variants = [dict(self.record, approval_status="waitlist"),
                    dict(self.record, event_tickets=[dict(self.record["event_tickets"][0], is_captured=False)]),
                    dict(self.record, event_tickets=self.record["event_tickets"] * 2)]
        for record in variants:
            self.record = record
            self.assertEqual(self.engine.scan(QR), "error")
        self.assertEqual(self.writes, 0)

    def test_untrusted_qr_never_reaches_writer(self):
        for bad in [QR.replace("evt-test", "evt-other"), QR.replace("https:", "http:"),
                    QR.replace("luma.com", "luma.com.evil.test"),
                    QR.replace("luma.com", "user@luma.com"), QR + "&pk=g-other", QR + "#x",
                    QR.replace("g-test", "%0aheader"), "gst-123", QR + "\n"]:
            self.assertEqual(self.engine.scan(bad), "error", bad)
        self.assertEqual(self.writes, 0)
        self.assertEqual(parse_qr(QR.replace("g-test", "abc123"), "evt-test")[0], "abc123")

    def test_network_failure_never_signals_success(self):
        def broken(_):
            raise CheckInError("offline")
        self.engine.luma = type("Offline", (), {"guest": staticmethod(broken)})()
        self.assertEqual(self.engine.scan(QR), "error")
        self.assertEqual(self.writes, 0)

    def test_malformed_attendance_is_not_success(self):
        for invalid in (True, "", "yesterday"):
            self.record["event_tickets"][0]["checked_in_at"] = invalid
            self.assertEqual(self.engine.scan(QR), "error")
        self.assertNotIn("success", self.signals)
        self.assertEqual(self.writes, 0)

    def test_different_ticket_after_write_is_not_success(self):
        original_write = self.check_in
        def change_ticket(url):
            original_write(url)
            self.record["event_tickets"][0]["id"] = "tkt-unrelated"
        self.engine.writer = type("Writer", (), {"check_in": staticmethod(change_ticket)})()
        with self.assertRaises(BoothLocked):
            self.engine.scan(QR)
        self.assertNotIn("success", self.signals)

    def test_frame_debounce_requires_stability_and_removal(self):
        gate = ScanGate()
        self.assertIsNone(gate.accept([QR], 0))
        self.assertIsNone(gate.accept([QR], .1))
        self.assertEqual(gate.accept([QR], .2), QR)
        self.assertIsNone(gate.accept([QR], 4))
        gate.accept([], 5)
        gate.accept([], 6.1)
        gate.accept([QR], 7)
        gate.accept([QR], 7.1)
        self.assertEqual(gate.accept([QR], 7.2), QR)
        self.assertIsNone(gate.accept([QR, "other"], 8))


if __name__ == "__main__":
    unittest.main()
