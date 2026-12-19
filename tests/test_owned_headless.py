"""Synthetic process ownership checks, independent of CLI behaviour."""
import io
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import Mock, call, patch

from antigravity_local_mcp import headless, platforms, windows
from antigravity_local_mcp.errors import BridgeError
from tests.test_owned_processes import _HOLD, retained_liveness


_PRINT = """
import json, subprocess, sys
from pathlib import Path
prompt = json.loads(sys.stdin.buffer.readline())
with open("received", "a") as log:
    print(prompt["message"]["content"], file=log)
stream = None if Path("inherited").exists() else subprocess.DEVNULL
child = subprocess.Popen([sys.executable, "-B", "helper.py", "guard"],
                         stdin=subprocess.DEVNULL, stdout=stream, stderr=stream)
Path("pid").write_text(str(child.pid))
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "done"}}), flush=True)
"""


class OwnedHeadlessTests(unittest.TestCase):
    @contextmanager
    def owned(self, *, inherited=False):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as handles:
            root = Path(folder)
            guard = handles.enter_context((root / "guard").open("x+b"))
            platforms.lock_file(guard.fileno())
            (root / "helper.py").write_text(_HOLD)
            program = root / "root.py"
            program.write_text(_PRINT)
            if inherited:
                (root / "inherited").touch()
            result = threading.Event()
            run = headless.HeadlessRun([sys.executable, str(program)], cwd=root, env=None, prompt_text="once",
                                       on_event=lambda item: result.set() if item["kind"] == "result" else None,
                                       defer_prompt=True)
            alive = None
            run.start()
            try:
                if sys.platform == "win32":
                    self.assertTrue(platforms.job_running(run.job_name))
                self.assertFalse((root / "received").exists())
                run.release_prompt()
                self.assertTrue(result.wait(8))
                alive = handles.enter_context(retained_liveness(int((root / "pid").read_text())))
                self.assertTrue(alive())
                yield run, alive
                self.assertEqual((root / "received").read_text().splitlines(), ["once"])
            finally:
                platforms.unlock_file(guard.fileno())
                try:
                    if run.exit_code is None:
                        run.terminate()
                    run.wait(8)
                    if not run.cleanup_confirmed:
                        run.retry_cleanup()
                finally:
                    # Even a failing assertion must let the fixture close its
                    # guard before TemporaryDirectory tries to remove it.
                    if alive is not None:
                        platforms.wait_empty(alive)

    def test_clean_exit_reaps_helpers_before_returning_the_native_result(self):
        for inherited in (False, True):
            with self.subTest(inherited=inherited), self.owned(inherited=inherited) as (run, alive):
                report = run.wait(8)
                self.assertEqual(report["exit_code"], 0)
                self.assertEqual(report["outcome"]["status"], "completed")
                self.assertEqual(report["result"], {"status": "SUCCESS", "response": "done"})
                self.assertTrue(run.cleanup_confirmed)
                self.assertFalse(alive())
                if sys.platform == "win32":
                    self.assertFalse(platforms.job_running(run.job_name))
                self.assertFalse(any(worker.is_alive() for worker in run._threads))
                with patch.object(run, "_kill_tree") as kill:
                    self.assertIs(report, run.wait())
                    run.retry_cleanup()
                    run.terminate()
                    kill.assert_not_called()

    def test_failed_cleanup_preserves_result_and_retries_owned_helper(self):
        with self.owned() as (run, alive):
            with patch.object(run, "_kill_tree", side_effect=PermissionError("fixture denial")):
                report = run.wait(8)
                self.assertEqual((run.exit_code, report["outcome"]["status"]), (0, "completed"))
                self.assertFalse(run.cleanup_confirmed)
                self.assertTrue(run.cleanup_error.uncertain)
                self.assertTrue(alive())
                with self.assertRaisesRegex(BridgeError, "fixture denial"):
                    run.retry_cleanup()
            run.retry_cleanup()
            self.assertTrue(run.cleanup_confirmed)
            self.assertIsNone(run.cleanup_error)
            self.assertFalse(alive())
            self.assertIs(report, run.wait())

    def test_inconclusive_verification_retries_only_the_probe(self):
        with self.owned() as (run, alive):
            with patch.object(run, "_verify_tree", side_effect=OSError("fixture query failure")):
                self.assertEqual(run.wait(8)["outcome"]["status"], "completed")
            self.assertFalse(run.cleanup_confirmed)
            with patch.object(run, "_kill_tree") as kill:
                run.retry_cleanup()
                kill.assert_not_called()
            self.assertTrue(run.cleanup_confirmed)
            self.assertFalse(alive())

    def test_zero_job_accounting_does_not_release_an_unsignalled_helper(self):
        root = Mock(pid=341, _handle=17, stdin=io.BytesIO(), stderr=io.BytesIO(),
                    stdout=io.BytesIO(b'{"event":"result","result":{"status":"SUCCESS","response":"ok"}}\n'))
        root.poll.return_value = root.wait.return_value = 0
        kernel = Mock()
        kernel.OpenProcess.return_value = 43
        kernel.WaitForSingleObject.side_effect = [windows.WAIT_TIMEOUT, 0]

        def query(handle, kind, pointer, size, returned):
            self.assertEqual(handle, 21)
            if kind == 3:
                kernel.TerminateJobObject.assert_not_called()
                pointer._obj.assigned = pointer._obj.count = 1
                pointer._obj.ids[0] = 342
            else:
                self.assertEqual(kind, 1)
                pointer._obj.active = int(not kernel.TerminateJobObject.called)
                pointer._obj.total = 2
            return True

        def member(process, job, result):
            self.assertEqual((process, job), (43, 21))
            result._obj.value = True
            return True

        kernel.QueryInformationJobObject.side_effect = query
        kernel.IsProcessInJob.side_effect = member
        job = windows.ProcessJob(kernel, 21)
        run = headless.HeadlessRun(["fixture"], cwd=".", env={}, prompt_text="once", on_event=Mock(),
                                   popen=Mock(return_value=root))
        with patch.object(sys, "platform", "win32"), patch.object(subprocess, "run") as utility, \
             patch.object(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, create=True), \
             patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
             patch.object(windows.ProcessJob, "assign", return_value=job):
            run.start()
            with patch.object(headless, "wait_empty", lambda probe, timeout: platforms.wait_empty(probe, timeout=0)):
                report = run.wait(5)
            self.assertEqual(report["outcome"]["status"], "completed")
            self.assertFalse(run.cleanup_confirmed)
            self.assertTrue(run.cleanup_error.uncertain)
            kernel.CloseHandle.assert_not_called()
            run.retry_cleanup()
            self.assertTrue(run.cleanup_confirmed)
            self.assertIs(report, run.wait())
            kernel.OpenProcess.assert_called_once_with(windows.SYNCHRONIZE | windows.PROCESS_QUERY_LIMITED_INFORMATION,
                                                       False, 342)
            kernel.TerminateJobObject.assert_called_once_with(21, 1)
            self.assertEqual(kernel.WaitForSingleObject.call_args_list, [call(43, 0), call(43, 0)])
            self.assertEqual(kernel.CloseHandle.call_args_list, [call(43), call(21)])
            utility.assert_not_called()
            root.kill.assert_not_called()

    def test_cancel_before_prompt_release_unblocks_writer_without_sending(self):
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "reader.py"
            program.write_text("import sys\nfrom pathlib import Path\nPath('input').write_bytes(sys.stdin.buffer.read())")
            run = headless.HeadlessRun([sys.executable, str(program)], cwd=folder, env=None, prompt_text="withheld",
                                       on_event=Mock(), defer_prompt=True)
            run.start()
            try:
                # Observe EOF directly. The child must see no prompt even if a
                # stop request leaves it alive long enough to read all input.
                with patch.object(run, "_kill_tree"):
                    run.terminate()
                    run.release_prompt()
                    run.wait(8)
                self.assertEqual((Path(folder) / "input").read_bytes(), b"")
            finally:
                if run.exit_code is None:
                    run._process.kill()
                    run.wait(8)

    def test_no_job_after_root_exit_remains_unverified_and_never_signals_a_pid(self):
        root = Mock(pid=341, stdin=io.BytesIO(), stderr=io.BytesIO(),
                    stdout=io.BytesIO(b'{"event":"result","result":{"status":"SUCCESS","response":"ok"}}\n'))
        del root._handle
        root.poll.return_value = root.wait.return_value = 0
        run = headless.HeadlessRun(["fixture"], cwd=".", env={}, prompt_text="x", on_event=Mock(),
                                   popen=Mock(return_value=root))
        with patch.object(sys, "platform", "win32"), patch.object(subprocess, "run") as utility, \
             patch.object(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, create=True), \
             patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
            run.start()
            self.assertEqual(run.wait(5)["outcome"]["status"], "completed")
            self.assertFalse(run.cleanup_confirmed)
            self.assertEqual(run.cleanup_method, "taskkill")
            with self.assertRaisesRegex(BridgeError, "root has exited"):
                run.retry_cleanup()
            utility.assert_not_called()
            root.kill.assert_not_called()

    def test_failed_live_taskkill_is_reported_even_if_root_fallback_succeeds(self):
        for failure, expected in ((None, "taskkill exited with code 5"),
                                  (FileNotFoundError(), "Could not run taskkill"),
                                  (subprocess.TimeoutExpired("taskkill", 5), "taskkill timed out")):
            with self.subTest(expected=expected), patch.object(sys, "platform", "win32"), \
                 patch.object(subprocess, "run", side_effect=failure, return_value=Mock(returncode=5)) as utility, \
                 patch.object(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, create=True), \
                 patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
                root = Mock(pid=342, stdin=io.BytesIO(), stderr=io.BytesIO(), stdout=io.BytesIO())
                del root._handle
                root.poll.return_value = None
                root.wait.return_value = 1
                run = headless.HeadlessRun(["fixture"], cwd=".", env={}, prompt_text="x", on_event=Mock(),
                                           popen=Mock(return_value=root))
                run.start()
                run.terminate()
                self.assertEqual(run.wait(5)["exit_code"], 1)
                self.assertFalse(run.cleanup_confirmed)
                self.assertIn(expected, run.cleanup_error.message)
                with self.assertRaisesRegex(BridgeError, expected):
                    run.retry_cleanup()
                utility.assert_called_once()
                root.kill.assert_called_once()
