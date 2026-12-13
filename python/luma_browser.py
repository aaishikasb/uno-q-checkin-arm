"""Dedicated staff browser. UI contract must be validated with a real test ticket."""

import os
from pathlib import Path
import re
from urllib.parse import parse_qs, urlencode, urlsplit

from checkin import BoothLocked, CheckInError, parse_qr


# Capture transient notifications in the page even between host polls. Baseline nodes are never results.
NATIVE_RESULT_OBSERVER = r"""
(() => {
  const install = () => {
    window.__braccioNativeResults?.observer.disconnect();
    const selector = '[role="status"][aria-live="polite"], [role="status"][aria-live="off"]';
    const baseline = new WeakSet(document.querySelectorAll(selector));
    const seen = new WeakSet();
    const state = {entries: [], cameraStopFailed: false, stopAfterResult: false};
    state.stopCamera = () => {
      try {
        for (const video of document.querySelectorAll('video'))
          for (const track of video.srcObject?.getTracks?.() || []) track.stop();
      } catch (_) { state.cameraStopFailed = true; }
    };
    state.capture = () => {
      if (location.origin !== 'https://luma.com' || location.search || location.hash ||
          !/^\/check-in\/evt-[A-Za-z0-9_-]+\/scan$/.test(location.pathname)) return;
      for (const node of document.querySelectorAll(selector)) {
        if (baseline.has(node) || seen.has(node) || !node.getClientRects().length ||
            getComputedStyle(node).visibility !== 'visible' || node.closest('[aria-hidden="true"]')) continue;
        const text = node.textContent.trim().replace(/\s+/g, ' ');
        if (!text) continue;
        seen.add(node);
        if (state.stopAfterResult && state.entries.length === 0) state.stopCamera();
        if (state.entries.length < 2) state.entries.push({url: location.href, text,
          live: node.getAttribute('aria-live'), background: node.parentElement?.style.backgroundColor});
      }
    };
    state.observer = new MutationObserver(state.capture);
    window.__braccioNativeResults = state;
    state.observer.observe(document, {subtree: true, childList: true, characterData: true,
                                     attributes: true, attributeFilter: ['style', 'class', 'hidden', 'aria-hidden']});
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install, {once: true});
  else install();
})();
"""


class LumaBrowser:
    def __init__(self, profile, button_name, headed=False):
        self.profile = Path(profile).resolve()
        self.button_name, self.headed = button_name, headed
        self.runtime = self.context = None
        self.guest_emails = {}
        self.express_event = None
        self.express_result_delivered = None

    def start(self):
        from playwright.sync_api import sync_playwright

        self.profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.profile.chmod(0o700)
        self.runtime = sync_playwright().start()
        options = {"headless": not self.headed, "locale": "en-US"}
        executable = os.getenv("CHROMIUM_EXECUTABLE")
        if executable:
            options["executable_path"] = executable
        try:
            self.context = self.runtime.chromium.launch_persistent_context(str(self.profile), **options)
        except Exception:
            self.runtime.stop()
            self.runtime = None
            raise
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        self.page.set_default_timeout(10000)
        self.context.add_init_script(NATIVE_RESULT_OBSERVER)

    def check_session(self, url):
        """Require a fresh, authorized check-in page; never click during a health check."""
        event_id = urlsplit(url).path.removeprefix("/check-in/")
        key, _ = parse_qr(url, event_id)
        _, checked = self.read_guest(event_id, key)
        if checked:
            raise BoothLocked("The reserved startup ticket is already checked in; replace it.")
        return self.page.get_by_role("button", name="Check In", exact=True)

    def _open(self, url):
        if self.context is None:
            self.start()
        response = self.page.goto(url, wait_until="domcontentloaded", timeout=20000)
        current, expected = urlsplit(self.page.url), urlsplit(url)
        if (response is None or not response.ok or current.scheme != "https"
                or current.netloc != "luma.com" or current.path != expected.path):
            raise BoothLocked("Luma staff access is unavailable. Sign in again before restarting.")

    def check_event_session(self, event_id):
        """Verify the event's staff scanner without opening or changing a registration."""
        if not re.fullmatch(r"evt-[A-Za-z0-9_-]+", event_id):
            raise BoothLocked("Invalid Luma event ID.")
        url = f"https://luma.com/check-in/{event_id}"
        try:
            self._open(url)
            self.page.get_by_placeholder("Search for a guest...", exact=True).wait_for(state="visible")
            scan = self.page.get_by_role("button", name="Scan", exact=True)
            scan.wait_for(state="visible")
            event = self.page.locator(
                f'a[href="/event/manage/{event_id}"], a[href="https://luma.com/event/manage/{event_id}"]')
            if self.page.url != url or scan.count() != 1 or not scan.is_enabled() or event.count() != 1:
                raise BoothLocked("Cannot verify staff access to this event.")
        except BoothLocked:
            raise
        except Exception:
            raise BoothLocked("Cannot verify Luma staff access. Check the network and sign in again.") from None

    def _search_guest(self, key, placeholder):
        from playwright.sync_api import expect

        self.page.get_by_placeholder(placeholder, exact=True).fill(key)
        # These are the staff guest-row labels observed in Luma, including their status and email.
        rows = self.page.get_by_role("button", name=re.compile(
            r"^(?=.*@)(?=.*\b(?:Going|Checked In|Not Going|Invited|Waitlist|Pending Approval)\b).+$"))
        empty = self.page.get_by_role("heading", name="No Guests Found", exact=True)
        try:
            expect(rows.or_(empty)).to_have_count(1, timeout=10000)
        except AssertionError:
            if rows.count() > 1:
                raise CheckInError("Multiple guests match this ticket. Please see the host.") from None
            raise
        if empty.is_visible():
            raise CheckInError("Ticket not found for this event. Please see the host.")
        emails = re.findall(r"[^\s@]+@[^\s@]+\.[^\s@]+", rows.inner_text())
        if len(emails) != 1:
            raise BoothLocked("Luma did not show an unambiguous guest identity.")
        rows.click()
        return emails[0]

    def open_express(self, event_id, *, automatic_result=False):
        """Open Luma's native Express scanner; Luma handles validation and attendance."""
        self.express_event = None
        self.express_result_delivered = None
        self.check_event_session(event_id)
        try:
            self.page.evaluate(NATIVE_RESULT_OBSERVER)
            configure_result_capture = """enabled => {
                const state = window.__braccioNativeResults;
                state.stopAfterResult = enabled;
                if (enabled && state.entries.length) state.stopCamera();
            }"""
            self.page.evaluate(configure_result_capture, automatic_result)
            self.page.get_by_role("button", name="Scan", exact=True).click()
            self.page.wait_for_url(f"https://luma.com/check-in/{event_id}/scan")
            self.page.evaluate(configure_result_capture, automatic_result)
            self.page.get_by_role("button", name="Scanner Options", exact=True).click()
            self.page.get_by_role(
                "button", name="Express Automatically check in guests upon scanning", exact=True
            ).click()
            self.page.get_by_role("button", name="Confirm", exact=True).click()
            self.page.get_by_role("heading", name="Scan Options", exact=True).wait_for(state="hidden")
            self.page.get_by_role("button", name="Scanner Options", exact=True).wait_for(state="visible")
            self.express_event = event_id
        except Exception:
            raise BoothLocked("Cannot open Luma Express. Open the event's staff scanner manually.") from None

    def poll_express_result(self, event_id):
        """Read a fresh, observed native result; never infer attendance from a counter or guest history."""
        url = f"https://luma.com/check-in/{event_id}/scan"
        try:
            options = self.page.get_by_role("button", name="Scanner Options", exact=True)
            if (self.express_event != event_id or self.page.url != url or options.count() != 1
                    or not options.is_visible() or not options.is_enabled()):
                raise BoothLocked("Native scanner session changed; verify attendance before restarting.")
            snapshot = self.page.evaluate("""() => {
                const state = window.__braccioNativeResults;
                return state ? {entries: state.entries, cameraStopFailed: state.cameraStopFailed} : null;
            }""")
            entries = snapshot['entries'] if snapshot else None
            if (entries is None or snapshot['cameraStopFailed'] or len(entries) > 1
                    or any(item.get('url') != url for item in entries)):
                raise BoothLocked("Native scanner result is unavailable or ambiguous; verify attendance.")
            if self.express_result_delivered or not entries:
                return None
            entry = entries[0]
            if entry.get('live') == 'polite' and entry.get('text') == 'This guest is already checked in.':
                self.express_result_delivered = entry
                return 'DUPLICATE'
            if (entry.get('live') == 'off' and entry.get('background') == 'var(--success-bg-color)'
                    and re.fullmatch(r'.{1,200} checked in\.', entry.get('text', ''))):
                self.express_result_delivered = entry
                return 'CHECKED'
            # shortcut: unknown notifications stay unresolved; add rejection after capturing its native DOM.
            return None
        except BoothLocked:
            raise
        except Exception:
            raise BoothLocked("Cannot read the native scanner result; verify attendance before restarting.") from None

    def finish_express_result(self, event_id):
        """Stop capture and reconcile the delivered notification before closing the native scanner."""
        try:
            if self.express_result_delivered is None:
                raise BoothLocked("No native result was delivered; verify attendance before restarting.")
            self.poll_express_result(event_id)  # Recheck the exact scanner route and staff controls.
            snapshot = self.page.evaluate("""() => {
                const state = window.__braccioNativeResults;
                if (!state) return null;
                state.stopCamera();
                state.observer.takeRecords();
                state.capture();
                return {url: location.href, entries: state.entries, cameraStopFailed: state.cameraStopFailed};
            }""")
            if (snapshot is None or snapshot['cameraStopFailed']
                    or snapshot['url'] != f'https://luma.com/check-in/{event_id}/scan'
                    or snapshot['entries'] != [self.express_result_delivered]):
                raise BoothLocked("Native results changed while closing; reconcile attendance before restarting.")
            # shortcut: one QR per activation; stopping camera tracks cannot cancel a native write already in flight.
            self.check_event_session(event_id)
            self.express_event = None
        except BoothLocked:
            raise
        except Exception:
            raise BoothLocked("Cannot close the native scanner reliably; verify attendance before restarting.") from None

    def read_guest(self, event_id, key):
        """Resolve a QR key through staff UI and verify its approved registration identity."""
        parse_qr(f"https://luma.com/check-in/{event_id}?{urlencode({'pk': key})}", event_id)
        if not key.startswith("g-"):
            raise CheckInError("Show the guest's original Luma ticket. Exported ticket keys need host check-in.")
        try:
            self.check_event_session(event_id)
            self._open(f"https://luma.com/event/manage/{event_id}/guests")
            email = self._search_guest(key, "Search")
            ticket_link = self.page.get_by_role("link", name="Ticket QR Code", exact=True)
            ticket_link.wait_for(state="visible")
            if ticket_link.count() != 1:
                raise BoothLocked("Cannot identify one Luma registration.")
            ticket_url = urlsplit(ticket_link.get_attribute("href") or "")
            if (ticket_url.scheme not in ("", "https") or ticket_url.netloc not in ("", "luma.com")
                    or ticket_url.path != f"/e/ticket/{event_id}"
                    or parse_qs(ticket_url.query) != {"pk": [key]} or ticket_url.fragment):
                raise BoothLocked("Luma's selected registration does not match this QR. No check-in attempted.")
            details = ticket_link.locator(
                "xpath=ancestor::*[.//*[self::button or @role='button'][normalize-space(.)='Going']][1]")
            if details.count() != 1 or details.locator("xpath=self::body | self::html").count():
                raise CheckInError("Registration is not approved. Please see the host.")
            going = details.get_by_role("button", name="Going", exact=True)
            if going.count() != 1 or not going.is_visible():
                raise CheckInError("Registration is not approved. Please see the host.")
            self.check_event_session(event_id)
            if self._search_guest(key, "Search for a guest...") != email:
                raise BoothLocked("Luma selected a different guest. No check-in attempted.")
            self.page.wait_for_url(re.compile(
                rf"https://luma\.com/check-in/{re.escape(event_id)}\?guest=gst-[A-Za-z0-9_-]+$"))
            guest_id = parse_qs(urlsplit(self.page.url).query)["guest"][0]
            self.guest_emails[(event_id, guest_id)] = email
            return self.read_guest_id(event_id, guest_id)
        except (BoothLocked, CheckInError):
            raise
        except Exception:
            raise BoothLocked("Cannot verify this ticket in Luma. Check staff access and the network.") from None

    def read_guest_id(self, event_id, guest_id):
        """Reload an exact guest and require one unambiguous attendance control."""
        if not re.fullmatch(r"evt-[A-Za-z0-9_-]+", event_id) or not re.fullmatch(r"gst-[A-Za-z0-9_-]+", guest_id):
            raise BoothLocked("Invalid Luma guest identity.")
        url = f"https://luma.com/check-in/{event_id}?{urlencode({'guest': guest_id})}"
        try:
            email = self.guest_emails.get((event_id, guest_id))
            if email is None:
                raise BoothLocked("This guest has not been matched to a verified ticket QR.")
            self._open(url)
            actions = self.page.get_by_role("button", name=re.compile(r"^(?:Check In|Undo Check In)$"))
            actions.wait_for(state="visible")
            # The observed detail container owns both the Going and attendance buttons.
            details = actions.locator(
                "xpath=ancestor::*[.//*[self::button or @role='button'][normalize-space(.)='Going']][1]")
            if details.count() != 1 or details.locator("xpath=self::body | self::html").count():
                raise BoothLocked("Cannot isolate this guest's attendance controls.")
            identity = details.get_by_text(email, exact=True)
            identity.wait_for(state="visible")
            going = details.get_by_role("button", name="Going", exact=True)
            if (self.page.url != url or identity.count() != 1 or going.count() != 1
                    or actions.count() != 1 or not actions.is_enabled()
                    or details.get_by_role("checkbox").count() or details.get_by_role("radio").count()):
                raise BoothLocked("Luma attendance state is ambiguous. Stop and verify this guest.")
            checked = actions.inner_text().strip() == "Undo Check In"
            return guest_id, checked
        except BoothLocked:
            raise
        except Exception:
            raise BoothLocked("Cannot read current Luma attendance. Stop and verify this guest.") from None

    def check_in_guest(self, event_id, guest_id):
        _, checked = self.read_guest_id(event_id, guest_id)
        if checked:
            return
        self.page.get_by_role("button", name="Check In", exact=True).click()
        self.page.wait_for_url(f"https://luma.com/check-in/{event_id}", timeout=10000)

    def check_in(self, url):
        event_id = urlsplit(url).path.removeprefix("/check-in/")
        key, _ = parse_qr(url, event_id)
        guest_id, checked = self.read_guest(event_id, key)
        if not checked:
            self.check_in_guest(event_id, guest_id)

    def close(self):
        try:
            if self.context is not None:
                self.context.close()
        finally:
            if self.runtime is not None:
                self.runtime.stop()
            self.context = self.runtime = None
            self.express_event = None
