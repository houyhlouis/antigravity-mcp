"""Darwin process-group probes at the shared ACP and headless cleanup boundary."""
import errno
import unittest
from unittest.mock import call, patch

from antigravity_local_mcp import platforms


class DarwinGroupTests(unittest.TestCase):
    def setUp(self):
        self.system = self.enterContext(patch.object(platforms, "sys", platform="darwin"))
        self.os = self.enterContext(patch.object(platforms, "os"))
        self.os.getpgrp.return_value = 7
        self.clock = self.enterContext(patch.object(platforms, "time"))
        self.denied = PermissionError(errno.EPERM, "Operation not permitted")

    def test_reaping_retries_only_the_probe_until_the_group_disappears(self):
        self.clock.monotonic.side_effect = [0, .01, .02, .03]
        self.os.killpg.side_effect = [None, self.denied, self.denied, ProcessLookupError()]
        platforms.wait_empty(platforms.group_running, 42)
        self.assertEqual(self.os.killpg.call_args_list, [call(42, 0)] * 4)
        self.assertEqual(self.clock.sleep.call_count, 3)
        self.os.kill.assert_not_called()

    def test_persistent_eperm_stays_unverified_at_the_original_deadline(self):
        self.clock.monotonic.side_effect = [0, .01, .02]
        self.os.killpg.side_effect = self.denied
        with self.assertRaises(PermissionError) as error:
            platforms.wait_empty(platforms.group_running, 42, timeout=.02)
        self.assertIs(error.exception, self.denied)
        self.assertEqual(self.os.killpg.call_args_list, [call(42, 0)] * 2)
        self.clock.sleep.assert_called_once_with(.01)

    def test_group_signal_and_standalone_probe_denials_still_propagate(self):
        self.os.kill.side_effect = ProcessLookupError()
        self.os.killpg.side_effect = self.denied
        with patch.object(platforms, "signal", SIGKILL=9), self.assertRaises(PermissionError):
            platforms.kill_owned_group(42, root_exited=True)
        with self.assertRaises(PermissionError):
            platforms.group_running(42)
        self.os.kill.assert_called_once_with(42, 0)
        self.assertEqual(self.os.killpg.call_args_list, [call(42, 9), call(42, 0)])
        self.clock.sleep.assert_not_called()

    def test_other_permission_errors_propagate_immediately(self):
        for system, code in (("linux", errno.EPERM), ("darwin", errno.EACCES)):
            with self.subTest(system=system, code=code):
                self.system.platform = system
                self.os.killpg.side_effect = PermissionError(code, "Denied")
                with self.assertRaises(PermissionError):
                    platforms.wait_empty(platforms.group_running, 42)
                self.clock.sleep.assert_not_called()
