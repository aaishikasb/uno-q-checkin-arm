"""QR validation and Luma-confirmed check-in; no local attendance substitutes."""

import json
import re
import time
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class CheckInError(Exception):
    pass


class BoothLocked(CheckInError):
    """Staff intervention is required before accepting another ticket."""


def parse_qr(raw, event_id):
    if not isinstance(raw, str) or len(raw) > 2048 or any(ord(c) < 33 for c in raw):
        raise CheckInError("Not a valid Luma ticket QR.")
    try:
        url = urlsplit(raw)
        query = parse_qs(url.query, keep_blank_values=True, max_num_fields=10)
    except ValueError:
        raise CheckInError("Not a valid Luma ticket QR.") from None
    if (url.scheme != "https" or url.netloc not in ("luma.com", "lu.ma")
            or url.fragment or url.path != f"/check-in/{event_id}"):
        raise CheckInError("Show a Luma ticket for this event.")
    keys = query.get("pk", [])
    if len(keys) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", keys[0]):
        raise CheckInError("Invalid ticket key.")
    return keys[0], f"https://luma.com/check-in/{event_id}?{urlencode({'pk': keys[0]})}"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward the calendar API key to a redirect target.


class Luma:
    def __init__(self, event_id, api_key):
        self.event_id, self.api_key = event_id, api_key
        self.http = build_opener(NoRedirect)

    def guest(self, key):
        url = "https://public-api.luma.com/v1/events/guests/get?" + urlencode(
            {"event_id": self.event_id, "id": key})
        req = Request(url, headers={"x-luma-api-key": self.api_key, "Accept": "application/json"})
        try:
            with self.http.open(req, timeout=8) as response:
                data = response.read(1_000_001)
            if len(data) > 1_000_000:
                raise CheckInError("Unexpected Luma response.")
            guest = json.loads(data)
        except HTTPError as exc:
            exc.close()
            messages = {401: "Luma API key is invalid.", 403: "No access to this event.",
                        404: "Ticket not found.", 429: "Luma rate limit; please wait and rescan."}
            if exc.code in (401, 403):
                raise BoothLocked(messages[exc.code]) from None
            raise CheckInError(messages.get(exc.code, "Luma is unavailable; please rescan later.")) from None
        except (URLError, TimeoutError, OSError, ValueError):
            raise CheckInError("Cannot verify with Luma; please rescan later.") from None
        if not isinstance(guest, dict):
            raise CheckInError("Unexpected Luma response.")
        # An invalidated ticket key can still resolve to a guest with other valid tickets.
        if guest.get("is_ticket_key_invalidated") is True:
            raise CheckInError("This ticket is no longer valid. Please see the host.")
        if guest.get("is_ticket_key_invalidated") is not False:
            raise CheckInError("Luma did not confirm ticket validity. Please see the host.")
        return guest


def ticket_for(guest):
    if not isinstance(guest.get("id"), str) or not guest["id"]:
        raise CheckInError("Luma did not return a guest identity.")
    if guest.get("approval_status") != "approved":
        raise CheckInError("Registration is not approved. Please see the host.")
    tickets = guest.get("event_tickets")
    # ponytail: one ticket per registration; add explicit ticket mapping before group admission.
    if not isinstance(tickets, list) or len(tickets) != 1:
        raise CheckInError("Group or missing tickets: please see the host.")
    ticket = tickets[0]
    if not isinstance(ticket, dict) or not isinstance(ticket.get("id"), str):
        raise CheckInError("Incomplete ticket record from Luma.")
    if "checked_in_at" not in ticket:
        raise CheckInError("Luma did not return attendance status.")
    if ticket["checked_in_at"] is not None:
        try:
            timestamp = datetime.fromisoformat(ticket["checked_in_at"].replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise CheckInError("Invalid attendance timestamp from Luma.") from None
    if ticket.get("is_captured") is not True:
        raise CheckInError("Ticket payment/registration is incomplete.")
    return ticket


class CheckIn:
    def __init__(self, event_id, luma, writer, feedback, *, sleep=time.sleep, attempts=5):
        self.event_id, self.luma, self.writer = event_id, luma, writer
        self.feedback, self.sleep, self.attempts = feedback, sleep, attempts
        self.probe_ticket_id = None

    def preflight(self, raw):
        """Verify API access and staff browser access without admitting the reserved guest."""
        try:
            key, url = parse_qr(raw, self.event_id)
            ticket = ticket_for(self.luma.guest(key))
            if ticket["checked_in_at"]:
                raise CheckInError("The reserved startup ticket is already checked in; replace it.")
            self.writer.check_session(url)
        except CheckInError as exc:
            raise BoothLocked(f"Startup/session check failed: {exc}") from None
        self.probe_ticket_id = ticket["id"]

    def scan(self, raw):
        write_attempted = False
        try:
            key, url = parse_qr(raw, self.event_id)
            self.feedback("checking", "Checking your ticket…")
            before = self.luma.guest(key)
            ticket = ticket_for(before)
            if ticket["id"] == self.probe_ticket_id:
                raise CheckInError("This ticket is reserved for booth startup checks.")
            if ticket["checked_in_at"]:
                self.feedback("duplicate", "This ticket is already checked in.")
                return "duplicate"
            write_failed = False
            try:
                write_attempted = True
                self.writer.check_in(url)
            except BoothLocked:
                raise
            except Exception:
                # A click may have reached Luma before a timeout. Always read back first.
                write_failed = True
            for _ in range(self.attempts):
                self.sleep(2)
                after = self.luma.guest(key)
                current = ticket_for(after)
                if after.get("id") != before.get("id") or current["id"] != ticket["id"]:
                    raise CheckInError("Ticket changed during verification. Please see the host.")
                if current["checked_in_at"]:
                    self.feedback("success", "Checked in with Luma. Welcome!")
                    return "success"
            # A session may expire between showing the button and submitting the write.
            # Read back first, then verify browser access before allowing another guest.
            self.writer.check_session(url)
            if write_failed:
                raise CheckInError("Luma check-in could not be confirmed. Check browser login/setup.")
            raise CheckInError("Arrival not confirmed by Luma. Please rescan or see the host.")
        except BoothLocked:
            raise
        except CheckInError as exc:
            if write_attempted:
                raise BoothLocked(
                    f"Check-in outcome is uncertain: {exc} Verify this guest in Luma before restarting.") from None
            self.feedback("error", str(exc))
            return "error"


class BrowserCheckIn:
    """Verify manager access while current-ticket eligibility remains unavailable in the UI."""

    def __init__(self, event_id, writer, feedback):
        self.event_id, self.writer, self.feedback = event_id, writer, feedback

    def preflight(self, raw=None):
        self.writer.check_event_session(self.event_id)
        self._unsupported()

    def scan(self, raw):
        self._unsupported()

    @staticmethod
    def _unsupported():
        # The observed "1 Ticket" is history, not the current valid-ticket inventory.
        raise BoothLocked(
            "Manager access is verified, but Luma does not expose current ticket eligibility here. "
            "Use Luma's staff scanner; automatic browser-only check-in remains disabled.")


class ScanGate:
    """Require a stable code and removal before repeating a scan."""
    def __init__(self):
        self.last = None
        self.count = 0
        self.blocked = None
        self.absent_since = None

    def accept(self, codes, now):
        if not codes:
            if self.absent_since is None:
                self.absent_since = now
            if now - self.absent_since >= 1:
                self.blocked = None
            self.last, self.count = None, 0
            return None
        self.absent_since = None
        if len(codes) != 1:
            self.last, self.count = None, 0
            return None
        code = codes[0]
        self.count = self.count + 1 if code == self.last else 1
        self.last = code
        if self.count < 3 or code == self.blocked:
            return None
        self.blocked = code
        return code
