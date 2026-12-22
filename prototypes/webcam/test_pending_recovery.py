"""Pending recovery regression tests; never use real journals, RunOnce or session objects."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

import recovery as r


class PendingRecoveryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(r, 'PATH', root / 'desktop-recovery.json'))
        self.enterContext(patch.object(r, 'DRIVER_SETTINGS', root / 'driver.xml'))
        self.login = self.enterContext(patch.object(r, 'login_recovery'))
        self.cursor = self.enterContext(patch.object(r, 'desktop_cursor'))
        self.host = self.enterContext(patch.object(r, 'wait_for_host'))
        self.events = self.enterContext(patch.object(r, 'win32event', wraps=r.win32event))
        self.events.CreateMutex = Mock()
        self.events.CreateEvent = Mock()
        self.events.WaitForSingleObject = Mock()
        self.events.ReleaseMutex = Mock()
        self.events.ResetEvent = Mock()
        self.events.SetEvent = Mock()
        self.events.WAIT_OBJECT_0 = 0
        self.events.WAIT_ABANDONED = 128
        self.events.WAIT_TIMEOUT = 258
        self.events.WaitForSingleObject.return_value = 0
        self.session = Mock()
        self.paths = [root / name for name in ('desktop-recovery.json', 'physical-displays-recovery.json',
                                                'driver-count-recovery')]

    def recover(self, *args):
        with r.session_guard(self.session, list(args) or ['--recover-pending']) as stop:
            self.assertIsNone(stop)

    def test_all_subsets_and_partial_cleanup(self):
        for mask in range(8):
            with self.subTest(mask=mask):
                self.login.reset_mock()
                pending = [p for i, p in enumerate(self.paths) if mask & (1 << i)]
                for p in pending:
                    p.touch()
                self.assertEqual(r.pending_recovery(), bool(mask))
                for p in pending:
                    self.login.assert_not_called()
                    r.clear_record(p)
                    self.assertFalse(p.exists())
                self.assertFalse(r.pending_recovery())
                if mask:
                    self.login.assert_called_once_with(False)

    def test_driver_only_lifetime(self):
        original = b'<monitors><count>6</count></monitors>'
        r.DRIVER_SETTINGS.write_bytes(original)
        with r.single_head_driver(r.DRIVER_SETTINGS):
            self.login.assert_called_once_with(True)
            self.assertEqual(self.paths[2].read_bytes(), b'6')
        self.assertEqual(r.DRIVER_SETTINGS.read_bytes(), original)
        self.assertEqual(self.login.call_args_list, [call(True), call(False)])

    def test_driver_only_login(self):
        self.paths[2].write_bytes(b'6')
        r.DRIVER_SETTINGS.write_bytes(b'<monitors><count>1</count></monitors>')
        self.recover()
        self.assertEqual(r.DRIVER_SETTINGS.read_bytes(), b'<monitors><count>6</count></monitors>')
        self.assertFalse(self.paths[2].exists())
        self.assertEqual(self.login.call_args_list, [call(True), call(False)])
        self.assertFalse(self.session.mock_calls)

    def test_driver_failure_keeps_retry(self):
        self.paths[2].write_bytes(b'invalid')
        with self.assertRaises(ValueError):
            self.recover()
        self.assertTrue(self.paths[2].exists())
        self.login.assert_called_with(True)
        self.assertNotIn(call(False), self.login.call_args_list)

    def test_busy_owner_not_stopped_or_restored(self):
        self.events.WaitForSingleObject.return_value = 258
        with patch.object(r, 'restore') as restore:
            for p in self.paths:
                p.touch()
                self.login.reset_mock()
                self.recover()
                self.login.assert_called_with(True)
                self.assertTrue(p.exists())
                p.unlink()
            restore.assert_not_called()
        self.assertEqual(self.events.WaitForSingleObject.call_count, 3)
        for wait in self.events.WaitForSingleObject.call_args_list:
            self.assertTrue(0 < wait.args[1] <= 60000)
        self.events.SetEvent.assert_not_called()
        self.events.ResetEvent.assert_not_called()
        self.events.ReleaseMutex.assert_not_called()

    def test_owner_finished_during_wait(self):
        self.paths[2].touch()
        def finish(*_):
            self.paths[2].unlink()
            return 0
        self.events.WaitForSingleObject.side_effect = finish
        with patch.object(r, 'restore') as restore:
            self.recover()
            restore.assert_not_called()
        self.events.ResetEvent.assert_not_called()
        self.login.assert_called_with(False)

    def test_stale_watchdog_cannot_consume_driver_or_new_generation(self):
        self.paths[2].write_bytes(b'6')
        with patch.object(r, 'restore') as restore, patch.object(r, 'restore_physical_displays') as physical:
            self.recover('--watch', '42', 'old')
            self.paths[1].write_text('{"id":"new"}', encoding='utf-8')
            self.recover('--watch', '42', 'old')
            restore.assert_not_called()
            physical.assert_not_called()
            self.events.ResetEvent.assert_not_called()
            self.login.assert_not_called()
            self.recover('--watch', '42', 'new')
            restore.assert_called_once_with(self.session)
            physical.assert_called_once_with(self.session)

    def test_clean_login_is_inert(self):
        self.recover()
        self.login.assert_not_called()
        self.cursor.assert_not_called()
        self.events.CreateMutex.assert_not_called()
