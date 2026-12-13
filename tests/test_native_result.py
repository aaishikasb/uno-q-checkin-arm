"""Opt-in native toast regressions using the result DOM observed on November 6."""

import os
import unittest

import test_browser
from luma_browser import NATIVE_RESULT_OBSERVER
from checkin import BoothLocked


@unittest.skipUnless(os.getenv('RUN_BROWSER_TEST') == '1', 'Opt in with RUN_BROWSER_TEST=1')
class NativeResultTests(unittest.TestCase):
    setUp = test_browser.BrowserTests.setUp
    tearDown = test_browser.BrowserTests.tearDown
    serve = test_browser.BrowserTests.serve

    def open_scanner(self):
        self.browser.open_express('evt-test', automatic_result=True)
        self.assertIsNone(self.browser.poll_express_result('evt-test'))

    def toast(self, text, live='polite', background='', hidden=False):
        self.browser.page.evaluate('''({text, live, background, hidden}) => {
          const wrapper = document.createElement('div');
          wrapper.id = 'native-toast';
          wrapper.style.backgroundColor = background;
          wrapper.hidden = hidden;
          const status = document.createElement('div');
          status.setAttribute('role', 'status');
          status.setAttribute('aria-live', live);
          status.textContent = text;
          wrapper.append(status);
          document.body.append(wrapper);
        }''', dict(text=text, live=live, background=background, hidden=hidden))

    def test_new_duplicate_toast_survives_removal_and_delivers_only_once(self):
        self.open_scanner()
        self.toast('This guest is already checked in.')
        self.browser.page.locator('#native-toast').evaluate('(node) => node.remove()')
        self.assertEqual(self.browser.poll_express_result('evt-test'), 'DUPLICATE')
        self.assertIsNone(self.browser.poll_express_result('evt-test'))
        self.browser.open_express('evt-test', automatic_result=True)
        self.assertIsNone(self.browser.poll_express_result('evt-test'))

    def test_new_success_requires_attendee_and_observed_success_background(self):
        self.open_scanner()
        self.toast('Test checked in.', live='off', background='var(--success-bg-color)')
        self.assertEqual(self.browser.poll_express_result('evt-test'), 'CHECKED')
        self.assertIsNone(self.browser.poll_express_result('evt-test'))

    def test_first_notification_stops_video_tracks_before_host_poll_and_finish_closes(self):
        self.open_scanner()
        self.browser.page.evaluate('''() => {
          window.testTracks = [];
          for (let i = 0; i < 2; i++) {
            const canvas = document.createElement('canvas');
            const video = document.createElement('video');
            video.srcObject = canvas.captureStream(1);
            window.testTracks.push(...video.srcObject.getTracks());
            document.body.append(video);
          }
        }''')
        self.assertEqual(self.browser.page.evaluate('testTracks.map(track => track.readyState)'), ['live', 'live'])
        self.toast('Test checked in.', live='off', background='var(--success-bg-color)')
        self.assertEqual(self.browser.page.evaluate('testTracks.map(track => track.readyState)'), ['ended', 'ended'])
        self.assertEqual(self.browser.poll_express_result('evt-test'), 'CHECKED')
        self.browser.finish_express_result('evt-test')
        self.assertEqual(self.browser.page.url, 'https://luma.com/check-in/evt-test')
        self.assertEqual(self.clicks, 0)  # Observer and close add no attendance writes.

    def test_second_result_after_delivery_blocks_finish_without_navigation(self):
        self.open_scanner()
        self.toast('Test checked in.', live='off', background='var(--success-bg-color)')
        self.assertEqual(self.browser.poll_express_result('evt-test'), 'CHECKED')
        self.toast('This guest is already checked in.')
        with self.assertRaises(BoothLocked):
            self.browser.finish_express_result('evt-test')
        self.assertEqual(self.browser.page.url, 'https://luma.com/check-in/evt-test/scan')
        self.assertEqual(self.clicks, 0)

    def test_standalone_express_does_not_stop_camera_on_result(self):
        self.browser.open_express('evt-test')
        self.browser.page.evaluate('''() => {
          const video = document.createElement('video');
          video.srcObject = document.createElement('canvas').captureStream(1);
          window.testTrack = video.srcObject.getTracks()[0];
          document.body.append(video);
        }''')
        self.toast('This guest is already checked in.')
        self.assertEqual(self.browser.page.evaluate('testTrack.readyState'), 'live')

    def test_finish_requires_prior_delivery_and_rejects_changed_entry(self):
        self.open_scanner()
        with self.assertRaises(BoothLocked):
            self.browser.finish_express_result('evt-test')
        self.toast('This guest is already checked in.')
        self.assertEqual(self.browser.poll_express_result('evt-test'), 'DUPLICATE')
        self.browser.page.evaluate("window.__braccioNativeResults.entries[0].text = 'Changed result'")
        with self.assertRaises(BoothLocked):
            self.browser.finish_express_result('evt-test')
        self.assertEqual(self.browser.page.url, 'https://luma.com/check-in/evt-test/scan')

    def test_counter_history_hidden_and_preexisting_nodes_are_not_results(self):
        self.open_scanner()
        self.browser.page.evaluate('''() => {
          document.body.insertAdjacentHTML('beforeend',
            '<div>1 Checked In</div><button>Test Checked In test@example.test</button>');
        }''')
        self.toast('This guest is already checked in.', hidden=True)
        self.assertIsNone(self.browser.poll_express_result('evt-test'))
        self.browser.page.locator('#native-toast').evaluate('(node) => node.remove()')
        self.toast('This guest is already checked in.')
        self.browser.page.evaluate(NATIVE_RESULT_OBSERVER)  # Existing notifications are baseline.
        self.browser.page.evaluate("document.body.append(document.createElement('span'))")
        self.assertIsNone(self.browser.poll_express_result('evt-test'))

    def test_unknown_or_incomplete_notifications_never_produce_success(self):
        for text, live, background in (
            ('checked in.', 'off', 'var(--success-bg-color)'),
            ('Test checked in.', 'off', 'var(--error-bg-color)'),
            ('Test checked in.', 'polite', 'var(--success-bg-color)'),
            ('This ticket is invalid.', 'polite', ''),
            ('Checking in Test...', 'off', 'var(--success-bg-color)'),
        ):
            with self.subTest(text=text, live=live, background=background):
                self.open_scanner()
                self.toast(text, live=live, background=background)
                self.assertIsNone(self.browser.poll_express_result('evt-test'))

    def test_multiple_results_and_changed_session_fail_closed(self):
        self.open_scanner()
        self.toast('This guest is already checked in.')
        self.toast('This guest is already checked in.')
        with self.assertRaises(BoothLocked):
            self.browser.poll_express_result('evt-test')
        self.open_scanner()
        with self.assertRaises(BoothLocked):
            self.browser.poll_express_result('evt-other')
        self.browser.page.evaluate("history.pushState({}, '', '/check-in/evt-other/scan')")
        self.toast('This guest is already checked in.')
        with self.assertRaises(BoothLocked):
            self.browser.poll_express_result('evt-test')
        self.open_scanner()
        self.browser.page.get_by_role('button', name='Scanner Options', exact=True).evaluate('(node) => node.remove()')
        with self.assertRaises(BoothLocked):
            self.browser.poll_express_result('evt-test')


if __name__ == '__main__':
    unittest.main()
