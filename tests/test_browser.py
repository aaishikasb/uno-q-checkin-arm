"""Opt-in browser regressions for the staff UI observed on November 5, 2026."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from luma_browser import LumaBrowser
from checkin import BoothLocked, BrowserCheckIn, CheckInError

QR = "https://luma.com/check-in/evt-test?pk=g-test"


@unittest.skipUnless(os.getenv("RUN_BROWSER_TEST") == "1", "Opt in with RUN_BROWSER_TEST=1")
class BrowserTests(unittest.TestCase):
    def setUp(self):
        self.profile = tempfile.TemporaryDirectory()
        self.browser = LumaBrowser(self.profile.name, "Check In")
        self.browser.start()
        self.browser.page.set_default_timeout(700)
        self.checked = False
        self.clicks = 0
        self.commit = True
        self.mode = "normal"
        self.signals = []
        self.browser.context.route("**/*", self.serve)
        self.engine = BrowserCheckIn("evt-test", self.browser,
                                     lambda status, _: self.signals.append(status))

    def tearDown(self):
        self.browser.close()
        self.profile.cleanup()

    def serve(self, route):
        parsed = urlsplit(route.request.url)
        query = parse_qs(parsed.query)
        email = "test@example.test"
        if self.mode == "signed_out":
            html = "<button>Sign In</button>"
        elif parsed.path == "/fixture/checkin":
            self.clicks += 1
            self.checked = self.commit
            if self.mode == "expires_after_write":
                self.mode = "signed_out"
            route.fulfill(status=200, body="ok")
            return
        elif parsed.path.endswith("/scan"):
            html = ('<button>List</button><button onclick="document.querySelector(\'section\').hidden=false">'
                    'Scanner Options</button><section hidden><h3>Scan Options</h3>'
                    '<button>Standard Open guest details upon scanning</button>'
                    '<button onclick="document.body.dataset.mode=\'express\'">'
                    'Express Automatically check in guests upon scanning</button>'
                    '<button onclick="document.querySelector(\'section\').hidden=true">Confirm</button></section>')
        elif parsed.path.endswith("/guests"):
            if self.mode == "unknown_key":
                html = '<input placeholder="Search"><h3>No Guests Found</h3>'
            elif query.get("uid"):
                key = "g-other" if self.mode == "wrong_backlink" else "g-test"
                status = "Not Going" if self.mode == "unapproved" else "Going"
                html = (f'<section><p>{email}</p><button>{status}</button><p>1 Ticket</p>'
                        f'<a href="/e/ticket/evt-test?pk={key}">Ticket QR Code</a></section>')
            else:
                # A stale one-row search response must still pass exact QR identity validation.
                html = ('<input placeholder="Search"><button onclick="location.href=\'?uid=usr-test\'">'
                        f'Test {email} Going 1m ago</button>')
        elif query.get("guest"):
            if self.mode == "wrong_detail":
                email = "other@example.test"
            action = "Undo Check In" if self.checked else "Check In"
            disabled = "disabled" if self.mode == "disabled" else ""
            html = ('<input placeholder="Search for a guest...">'
                    f'<section><p>{email}</p><button>Going</button><button {disabled} '
                    'onclick="fetch(\'/fixture/checkin\').then(()=>location.href=\'/check-in/evt-test\')">'
                    f'{action}</button></section>')
            if self.mode == "ambiguous_actions":
                html += "<button>Check In</button>"
            if self.mode == "group_selection":
                html = html.replace('</section>', '<label><input type="checkbox">Ticket 1</label></section>')
            if self.mode == "background_identity":
                html = ('<p>test@example.test</p><section role="dialog">'
                        '<p>other@example.test</p><button>Going</button><button>Check In</button></section>')
        else:
            if self.mode == "wrong_scanner":
                email = "other@example.test"
            html = ('<a href="/event/manage/evt-test">Test Event</a>'
                    '<button onclick="location.href=\'/check-in/evt-test/scan\'">Scan</button>'
                    '<input placeholder="Search for a guest...">'
                    '<button onclick="location.href=\'?guest=gst-test\'">'
                    f'Test Going {email}</button>')
        route.fulfill(status=200, content_type="text/html", body=html)

    def test_checkin_is_confirmed_by_reload_and_duplicate_never_writes(self):
        self.browser.check_event_session("evt-test")
        self.assertEqual(self.clicks, 0)
        self.assertEqual(self.browser.read_guest("evt-test", "g-test"), ("gst-test", False))
        self.browser.check_in_guest("evt-test", "gst-test")
        self.assertEqual(self.browser.read_guest_id("evt-test", "gst-test"), ("gst-test", True))
        self.browser.check_in_guest("evt-test", "gst-test")
        self.assertEqual(self.clicks, 1)

    def test_native_express_opens_correct_event_without_our_attendance_write(self):
        self.browser.open_express("evt-test")
        self.assertEqual(self.browser.page.url, "https://luma.com/check-in/evt-test/scan")
        self.assertEqual(self.browser.page.locator("body").get_attribute("data-mode"), "express")
        self.assertFalse(self.browser.page.get_by_role("button", name="Confirm", exact=True).is_visible())
        self.assertEqual(self.clicks, 0)
        self.mode = "signed_out"
        with self.assertRaises(BoothLocked):
            self.browser.open_express("evt-test")

    def test_api_adapter_uses_key_search_and_checks_session_without_writing(self):
        self.browser.check_session(QR)
        self.assertEqual(self.clicks, 0)
        self.browser.check_in(QR)
        self.assertEqual(self.browser.read_guest_id("evt-test", "gst-test"), ("gst-test", True))
        self.assertEqual(self.clicks, 1)

    def test_browser_only_blocks_writes_without_current_ticket_inventory(self):
        with self.assertRaisesRegex(BoothLocked, "current ticket eligibility"):
            self.engine.preflight()
        for checked in (False, True):
            self.checked = checked
            with self.assertRaisesRegex(BoothLocked, "current ticket eligibility"):
                self.engine.scan(QR)
        self.assertEqual(self.clicks, 0)
        self.assertEqual(self.signals, [])

    def test_expired_session_after_click_locks_without_second_write(self):
        self.mode = "expires_after_write"
        self.browser.read_guest("evt-test", "g-test")
        self.browser.check_in_guest("evt-test", "gst-test")
        with self.assertRaises(BoothLocked):
            self.browser.read_guest_id("evt-test", "gst-test")
        self.assertEqual(self.clicks, 1)
        self.assertNotIn("success", self.signals)

    def test_explicit_no_guest_result_is_recoverable(self):
        self.mode = "unknown_key"
        with self.assertRaisesRegex(CheckInError, "Ticket not found"):
            self.browser.read_guest("evt-test", "g-test")
        self.assertEqual(self.clicks, 0)

    def test_identity_and_eligibility_fail_closed(self):
        for mode in ("wrong_backlink", "wrong_scanner", "wrong_detail", "disabled",
                     "ambiguous_actions", "background_identity", "group_selection"):
            with self.subTest(mode=mode):
                self.mode = mode
                with self.assertRaises(BoothLocked):
                    self.browser.read_guest("evt-test", "g-test")
                self.assertEqual(self.clicks, 0)
        self.mode = "unapproved"
        with self.assertRaisesRegex(CheckInError, "not approved"):
            self.browser.read_guest("evt-test", "g-test")
        self.assertEqual(self.clicks, 0)

    def test_preflight_refuses_missing_auth(self):
        self.mode = "signed_out"
        with self.assertRaises(BoothLocked):
            self.browser.check_event_session("evt-test")
        self.assertEqual(self.clicks, 0)

    def test_wrong_event_and_exported_ticket_keys_never_write(self):
        with self.assertRaises(BoothLocked):
            self.browser.read_guest("evt-other", "g-test")
        with self.assertRaises(CheckInError):
            self.browser.read_guest("evt-test", "exported-key")
        self.assertEqual(self.clicks, 0)


if __name__ == "__main__":
    unittest.main()
