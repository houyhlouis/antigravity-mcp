"""Process-tree ownership and shutdown, including Win32 paths exercised with fakes."""
import asyncio
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call, patch

from antigravity_local_mcp import acp, agy_cli, platforms, windows
from antigravity_local_mcp.errors import BridgeError


class ForcedStopTests(unittest.IsolatedAsyncioTestCase):
    def process(self, returncode=None):
        root = Mock(pid=7234, returncode=returncode)
        root.wait = AsyncMock(return_value=1)
        return root

    async def test_taskkill_precedes_root_kill_if_job_or_taskkill_fails(self):
        for failure in ("nonzero", "timeout", "stalled_utility", "missing"):
            with self.subTest(failure=failure):
                root = self.process()
                job = Mock()
                job.kill.return_value = False
                calls = []
                utility = Mock(returncode=1)
                utility.wait = AsyncMock(return_value=1)
                if failure in ("timeout", "stalled_utility"):
                    utility.returncode = None
                    utility.wait.side_effect = [TimeoutError(), TimeoutError() if failure == "stalled_utility" else 1]
                async def start(*argv, **options):
                    calls.append("taskkill")
                    root.terminate.assert_not_called()
                    root.kill.assert_not_called()
                    self.assertTrue(argv[0].replace("\\", "/").endswith("/System32/taskkill.exe"))
                    self.assertEqual(argv[1:], ("/T", "/F", "/PID", str(root.pid)))
                    self.assertEqual(options["stdin"], subprocess.DEVNULL)
                    if failure == "missing":
                        raise FileNotFoundError()
                    return utility
                root.kill.side_effect = lambda: calls.append("kill")
                expected = {"nonzero": "taskkill exited with code 1", "missing": "Could not run taskkill"}
                with patch.object(sys, "platform", "win32"), patch.object(platforms, "child_process_options", return_value={}), \
                     patch.object(asyncio, "create_subprocess_exec", side_effect=start), \
                     self.assertRaisesRegex(OSError, expected.get(failure, "taskkill timed out")):
                    await platforms.terminate_tree(root, job)
                self.assertEqual(calls, ["taskkill", "kill"])
                if failure in ("timeout", "stalled_utility"):
                    utility.kill.assert_called_once_with()
                root.terminate.assert_not_called()
                root.wait.assert_awaited_once_with()
                job.kill.assert_called_once_with()

    async def test_job_is_used_even_after_root_exit_without_signalling_its_pid(self):
        for returncode in (None, 0):
            root = self.process(returncode)
            job = Mock()
            job.kill.return_value = True
            job.running.return_value = False
            with patch.object(sys, "platform", "win32"), patch.object(asyncio, "create_subprocess_exec") as spawn:
                await platforms.terminate_tree(root, job)
                spawn.assert_not_called()
            job.kill.assert_called_once_with()
            job.running.assert_called_once_with()
            root.kill.assert_not_called()
            root.terminate.assert_not_called()
            root.wait.assert_awaited_once_with()

    async def test_no_taskkill_on_dead_pid_and_no_root_kill_after_successful_taskkill(self):
        with patch.object(sys, "platform", "win32"), patch.object(platforms, "child_process_options", return_value={}):
            root = self.process(0)
            with patch.object(asyncio, "create_subprocess_exec") as spawn:
                with self.assertRaisesRegex(OSError, "root has exited"):
                    await platforms.terminate_tree(root)
                spawn.assert_not_called()
            root.returncode = None
            utility = Mock(returncode=0)
            async def finish():
                root.returncode = 1
                return 0
            utility.wait = AsyncMock(side_effect=finish)
            with patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=utility)):
                await platforms.terminate_tree(root)
            root.kill.assert_not_called()
            root.terminate.assert_not_called()

    async def test_posix_still_kills_owned_process_group(self):
        if sys.platform == "win32":
            self.skipTest("POSIX process groups")
        root = self.process()
        with patch.object(os, "killpg", side_effect=(None, ProcessLookupError())) as kill:
            await platforms.terminate_tree(root)
        self.assertEqual(kill.call_args_list, [call(root.pid, signal.SIGKILL), call(root.pid, 0)])
        root.wait.assert_awaited_once_with()

    @asynccontextmanager
    async def windows_peer(self, *, assigned=True):
        loop = asyncio.get_running_loop()
        root = self.process()
        root.stdout = asyncio.StreamReader()
        transport = Mock()
        popen = Mock(_handle=17)
        popen.poll.return_value = None
        transport.get_extra_info.return_value = popen
        stdout_pipe = Mock()
        stdout_pipe.close.side_effect = root.stdout.feed_eof
        transport.get_pipe_transport.side_effect = lambda fd: stdout_pipe if fd == 1 else None
        kernel = Mock()
        kernel.CreateJobObjectW.return_value = 21
        kernel.AssignProcessToJobObject.return_value = assigned
        kernel.TerminateJobObject.return_value = True
        native = Mock(kernel=kernel)
        native.descriptor.return_value = nullcontext(windows.SecurityAttributes())
        def query(handle, kind, pointer, size, returned):
            if kind == 9:
                pointer._obj.basic.flags = 0x2000
            return True
        kernel.QueryInformationJobObject.side_effect = query
        protocol = None
        async def spawn(factory, *argv, **kwargs):
            nonlocal protocol
            protocol = factory()
            return transport, protocol
        def exit_root(code=0, *, inherited=False):
            root.returncode = popen.poll.return_value = code
            protocol.root_exited.set()
            if not inherited:
                root.stdout.feed_eof()
        peer = acp.Peer(Mock(), Mock(), Mock())
        with patch.object(sys, "platform", "win32"), patch.object(loop, "subprocess_exec", side_effect=spawn), \
             patch.object(acp, "child_process_options", return_value={}), \
             patch.object(platforms, "child_process_options", return_value={}), \
             patch.object(asyncio.subprocess, "Process", return_value=root), \
             patch.object(windows, "last_error", return_value=0), patch.object(windows, "api", return_value=native):
            self.assertEqual(await peer.start(["fixture", "acp"], ".", None), root.pid)
            kernel.AssignProcessToJobObject.assert_called_once_with(21, 17)
            self.assertEqual(peer.job_name, kernel.CreateJobObjectW.call_args.args[1] if assigned else None)
            yield peer, kernel, stdout_pipe, exit_root

    async def test_acp_assigns_original_handle_and_releases_job_on_exit_or_forced_pipe_drain(self):
        for inherited_pipe in (False, True):
            with self.subTest(inherited_pipe=inherited_pipe):
                async with self.windows_peer() as (peer, kernel, stdout_pipe, exit_root):
                    exit_root(inherited=inherited_pipe)
                    if not inherited_pipe:
                        await asyncio.wait_for(asyncio.shield(peer.finished), 2)
                        kernel.CloseHandle.assert_called_once_with(21)
                    await asyncio.wait_for(peer.close(timeout=0.02), 2)
                    kernel.TerminateJobObject.assert_called_once_with(21, 1)
                    self.assertEqual([q.args[1] for q in kernel.QueryInformationJobObject.call_args_list], [9, 1, 3, 1, 1])
                    self.assertTrue(peer.cleanup_confirmed)
                    peer.on_exit.assert_called_once_with(0)
                    if inherited_pipe:
                        stdout_pipe.close.assert_called_once_with()
                    await peer.close()
                    kernel.TerminateJobObject.assert_called_once_with(21, 1)
                    kernel.CloseHandle.assert_called_once_with(21)

    async def test_failed_or_incomplete_job_cleanup_retains_original_handle_for_retry(self):
        wait_empty = platforms._wait_empty
        for failure in ("terminate", "query", "active"):
            with self.subTest(failure=failure):
                async with self.windows_peer() as (peer, kernel, _, exit_root):
                    def query(handle, kind, pointer, size, returned):
                        if kind == 3:
                            self.assertEqual(handle, 21)
                            return True
                        self.assertEqual((handle, kind), (21, 1))
                        if not kernel.TerminateJobObject.called:
                            return True
                        pointer._obj.active = int(failure == "active")
                        return failure != "query"
                    kernel.QueryInformationJobObject.side_effect = query
                    kernel.TerminateJobObject.return_value = failure != "terminate"
                    exit_root()
                    with patch.object(asyncio, "create_subprocess_exec") as spawn, \
                         patch.object(platforms, "_wait_empty", lambda running: wait_empty(running, timeout=0)), \
                         self.assertRaises(BridgeError) as error:
                        await peer.close()
                    self.assertTrue(error.exception.uncertain)
                    self.assertEqual(error.exception.extra["cleanup_method"], "windows_job")
                    self.assertFalse(peer.cleanup_confirmed)
                    self.assertEqual(peer.job.handle, 21)
                    peer.on_exit.assert_called_once_with(0)
                    kernel.CloseHandle.assert_not_called()
                    spawn.assert_not_called()
                    kernel.TerminateJobObject.return_value = True
                    kernel.QueryInformationJobObject.side_effect = None
                    kernel.QueryInformationJobObject.return_value = True
                    await asyncio.gather(peer.close(), peer.close(force=True))
                    self.assertTrue(peer.cleanup_confirmed)
                    self.assertIsNone(peer.cleanup_error)
                    self.assertEqual(peer.on_exit.call_args_list, [call(0), call(0)])
                    self.assertEqual(kernel.TerminateJobObject.call_args_list, [call(21, 1), call(21, 1)])
                    kernel.CloseHandle.assert_called_once_with(21)

    async def test_failed_taskkill_reports_uncertainty_and_never_retargets_the_dead_root(self):
        async with self.windows_peer(assigned=False) as (peer, kernel, _, exit_root):
            utility = Mock(returncode=5, wait=AsyncMock(return_value=5))
            async def start(*args, **kwargs):
                peer.process.stdin.close.assert_not_called()
                return utility
            peer.process.kill.side_effect = lambda: exit_root(1)
            with patch.object(asyncio, "create_subprocess_exec", side_effect=start) as spawn:
                for _ in range(2):
                    with self.assertRaisesRegex(BridgeError, "taskkill exited with code 5") as error:
                        await peer.close()
                    self.assertTrue(error.exception.uncertain)
                    self.assertFalse(peer.cleanup_confirmed)
                    self.assertEqual(peer.cleanup_method, "taskkill")
                spawn.assert_awaited_once()
            peer.process.kill.assert_called_once_with()
            peer.on_exit.assert_called_once_with(1)
            kernel.CloseHandle.assert_called_once_with(21)

    async def test_original_windows_handle_observes_exit_before_transport(self):
        root, transport = self.process(), Mock()
        transport.get_extra_info.return_value.poll.return_value = 0
        transport.get_pipe_transport.return_value = None
        with patch.object(sys, "platform", "win32"), patch.object(asyncio, "create_subprocess_exec") as spawn, \
             self.assertRaisesRegex(OSError, "root has exited"):
            await platforms.terminate_tree(root, transport=transport)
        spawn.assert_not_called()
        root.kill.assert_not_called()
        root.wait.assert_awaited_once()


class WindowsJobRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.native = Mock()
        self.attrs = windows.SecurityAttributes()
        self.native.descriptor.return_value = nullcontext(self.attrs)
        self.kernel = self.native.kernel
        self.kernel.CreateJobObjectW.return_value = 21
        self.kernel.AssignProcessToJobObject.return_value = True
        self.kernel.SetInformationJobObject.return_value = True
        self.kernel.OpenJobObjectW.return_value = 45
        self.enterContext(patch.object(sys, "platform", "win32"))
        self.enterContext(patch.object(windows, "api", return_value=self.native))
        self.error = self.enterContext(patch.object(windows, "last_error", return_value=0))

    def test_transient_query_truncated_list_and_recycled_pid_before_termination(self):
        job = windows.ProcessJob(self.kernel, 21)
        self.addCleanup(job.close)
        lists = iter([None, range(17), (42, 43), (42,)])
        self.error.return_value = 5

        def query(handle, kind, pointer, size, returned):
            data = pointer._obj
            if kind == 1:
                data.total = 3
                return True
            self.assertEqual((handle, kind), (21, 3))
            ids = next(lists)
            if ids is None:
                return False
            data.assigned = len(ids)
            data.count = min(data.assigned, len(data.ids))
            data.ids[:data.count] = ids[:data.count]
            return True

        def check(process, handle, result):
            self.assertEqual(handle, 21)
            result._obj.value = (process == 142)
            return True

        self.kernel.QueryInformationJobObject.side_effect = query
        self.kernel.OpenProcess.side_effect = [142, 143]
        self.kernel.IsProcessInJob.side_effect = check
        self.kernel.WaitForSingleObject.side_effect = [0xffffffff, 0]
        self.assertTrue(job.kill())
        self.kernel.TerminateJobObject.assert_called_once_with(21, 1)
        self.assertEqual([c.args[2] for c in self.kernel.OpenProcess.call_args_list], [42, 43])
        self.kernel.CloseHandle.assert_called_once_with(143)
        with self.assertRaisesRegex(OSError, "verify exit"):
            job.running()
        self.assertFalse(job.running())
        self.assertEqual(self.kernel.WaitForSingleObject.call_args_list, [call(142, 0), call(142, 0)])
        job.close()
        self.assertEqual(self.kernel.CloseHandle.call_args_list, [call(143), call(142), call(21)])

    def test_new_members_need_handles_even_when_termination_reports_an_empty_job(self):
        for arrival in ("during inspection", "during termination", "unobserved"):
            with self.subTest(arrival=arrival):
                kernel = Mock()
                job = windows.ProcessJob(kernel, 21)
                self.addCleanup(job.close)
                joined = False

                def query(handle, kind, pointer, size, returned):
                    nonlocal joined
                    if kind == 1:
                        pointer._obj.total = 1 + int(joined)
                    else:
                        self.assertEqual(kind, 3)
                        joined |= arrival == "during inspection"
                        if joined and arrival != "unobserved":
                            pointer._obj.assigned = pointer._obj.count = 1
                            pointer._obj.ids[0] = 42
                    return True

                def check(process, handle, result):
                    result._obj.value = True
                    return True

                kernel.QueryInformationJobObject.side_effect = query
                kernel.OpenProcess.return_value = 142
                kernel.IsProcessInJob.side_effect = check
                kernel.WaitForSingleObject.return_value = 0
                self.assertTrue(job.kill())
                joined = True
                if arrival == "unobserved":
                    with self.assertRaisesRegex(OSError, "membership changed"):
                        job.running()
                    kernel.CloseHandle.assert_not_called()
                    continue
                if arrival == "during termination":
                    self.assertTrue(job.running())
                self.assertFalse(job.running())
                kernel.WaitForSingleObject.assert_called_once_with(142, 0)
                kernel.CloseHandle.assert_called_once_with(142)

    def test_inaccessible_member_still_stops_the_job_but_cannot_prove_exit(self):
        job = windows.ProcessJob(self.kernel, 21)
        self.addCleanup(job.close)

        def query(handle, kind, pointer, size, returned):
            if kind == 3 and not self.kernel.TerminateJobObject.called:
                pointer._obj.assigned = pointer._obj.count = 1
                pointer._obj.ids[0] = 42
            return True

        self.kernel.QueryInformationJobObject.side_effect = query
        self.kernel.OpenProcess.return_value = None
        self.assertTrue(job.kill())
        self.kernel.TerminateJobObject.assert_called_once_with(21, 1)
        for _ in range(2):
            with self.assertRaisesRegex(OSError, "Cannot retain"):
                job.running()
        self.kernel.CloseHandle.assert_not_called()

    def test_failed_snapshot_retry_needs_every_original_member_or_full_lifetime_proof(self):
        for initial, total, ids, proven in (
            ("query", 1, (42,), True),
            ("query", 2, (42,), False),
            ("access", 2, (42,), True),
            ("access", 2, (), False),
            ("access", 2, (43,), False),
            ("access", 3, (42,), False),
        ):
            with self.subTest(initial=initial, total=total, ids=ids):
                kernel = Mock()
                job = windows.ProcessJob(kernel, 21)
                self.addCleanup(job.close)

                def query(handle, kind, pointer, size, returned):
                    attempts = kernel.TerminateJobObject.call_count
                    if not attempts and initial == "query":
                        return False
                    listed = (42,) if not attempts else ids if attempts == 1 else ()
                    if kind == 1:
                        pointer._obj.total = total if attempts else 2
                        pointer._obj.active = len(listed)
                    else:
                        self.assertEqual(kind, 3)
                        pointer._obj.assigned = pointer._obj.count = len(listed)
                        pointer._obj.ids[:len(listed)] = listed
                    return True

                def check(process, handle, result):
                    self.assertEqual((process, handle), (141, 21))
                    result._obj.value = True
                    return True

                kernel.QueryInformationJobObject.side_effect = query
                kernel.TerminateJobObject.side_effect = [False, True]
                kernel.OpenProcess.side_effect = [None] * (3 if initial == "access" else 0) + [141]
                kernel.IsProcessInJob.side_effect = check
                kernel.WaitForSingleObject.return_value = 0
                root = Mock()
                root.poll.return_value = 0
                with patch.object(subprocess, "run") as utility:
                    self.assertIn("root has exited", windows.terminate_popen_tree(root, job))
                    self.assertIsNone(windows.terminate_popen_tree(root, job))
                    utility.assert_not_called()
                    root.kill.assert_not_called()
                if proven:
                    self.assertFalse(job.running())
                else:
                    with self.assertRaises(OSError):
                        job.running()
                if ids:
                    kernel.WaitForSingleObject.assert_called_once_with(141, 0)
                    kernel.CloseHandle.assert_called_once_with(141)
                else:
                    kernel.WaitForSingleObject.assert_not_called()

    def test_probe_can_recover_original_member_without_repeating_a_successful_stop(self):
        job = windows.ProcessJob(self.kernel, 21)
        self.addCleanup(job.close)

        def query(handle, kind, pointer, size, returned):
            if kind == 1:
                pointer._obj.total = 2
                pointer._obj.active = int(self.kernel.WaitForSingleObject.call_count < 2)
            else:
                pointer._obj.assigned = pointer._obj.count = 1
                pointer._obj.ids[0] = 42
            return True

        def check(process, handle, result):
            result._obj.value = True
            return True

        self.kernel.QueryInformationJobObject.side_effect = query
        self.kernel.OpenProcess.side_effect = [None, None, None, 141]
        self.kernel.IsProcessInJob.side_effect = check
        self.kernel.WaitForSingleObject.side_effect = [windows.WAIT_TIMEOUT, 0]
        self.assertTrue(job.kill())
        self.assertTrue(job.running())
        self.kernel.CloseHandle.assert_not_called()
        self.assertFalse(job.running())
        self.kernel.CloseHandle.assert_called_once_with(141)
        self.kernel.TerminateJobObject.assert_called_once_with(21, 1)

    def test_private_job_requires_verified_kill_on_close_and_is_reopened_read_only(self):
        def query(handle, kind, pointer, size, returned):
            if kind == 9:
                self.assertEqual(handle, 21)
                pointer._obj.basic.flags = 0x2000
            else:
                self.assertEqual((handle, kind, size), (45, 1, 48))
                pointer._obj.active = 1
            return True
        self.kernel.QueryInformationJobObject.side_effect = query
        job = windows.ProcessJob.assign(Mock(_handle=17), recoverable=True)
        self.addCleanup(job.close)
        self.native.descriptor.assert_called_once_with()
        attrs, name = self.kernel.CreateJobObjectW.call_args.args
        self.assertIs(attrs._obj, self.attrs)
        self.assertFalse(attrs._obj.bInheritHandle)
        self.assertRegex(name, r"^Global\\AntigravityMCP\.Job\.v1\.[a-f0-9]{32}$")
        self.assertEqual(job.name, name)
        handle, kind, limits, _ = self.kernel.SetInformationJobObject.call_args.args
        self.assertEqual((handle, kind, limits._obj.basic.flags), (21, 9, 0x2000))
        self.kernel.AssignProcessToJobObject.assert_called_once_with(21, 17)
        self.assertTrue(platforms.job_running(name))
        self.kernel.OpenJobObjectW.assert_called_once_with(4, False, name)
        self.kernel.CloseHandle.assert_called_once_with(45)
        self.kernel.TerminateJobObject.assert_not_called()

    def test_collision_and_unverified_limits_do_not_confer_recovery_rights(self):
        for failure in ("collision", "set", "query", "flags"):
            with self.subTest(failure=failure):
                self.kernel.reset_mock()
                self.kernel.CreateJobObjectW.side_effect = [21, 22]
                self.error.return_value = 183 if failure == "collision" else 0
                self.kernel.SetInformationJobObject.return_value = failure != "set"
                self.kernel.QueryInformationJobObject.return_value = failure != "query"
                job = windows.ProcessJob.assign(Mock(_handle=17), recoverable=True)
                self.assertIsNone(job.name)
                self.kernel.CloseHandle.assert_called_once_with(21)
                self.kernel.AssignProcessToJobObject.assert_called_once_with(22, 17)
                self.assertEqual(self.kernel.CreateJobObjectW.call_args.args, (None, None))
                if failure == "collision":
                    self.kernel.SetInformationJobObject.assert_not_called()
                job.close()

    def test_unknown_or_inaccessible_jobs_are_not_evidence_of_absence(self):
        name = "Global\\AntigravityMCP.Job.v1." + "a" * 32
        for invalid in (None, "Global\\unrelated", name + "x"):
            with self.assertRaises(OSError):
                platforms.job_running(invalid)
        self.kernel.OpenJobObjectW.assert_not_called()
        self.kernel.OpenJobObjectW.return_value = None
        self.error.return_value = 5
        with self.assertRaises(OSError):
            platforms.job_running(name)
        self.error.return_value = 2
        self.assertFalse(platforms.job_running(name))
        self.kernel.TerminateJobObject.assert_not_called()


class WindowsQueryTests(unittest.TestCase):
    def test_readonly_cli_child_has_a_job_and_timeout_kills_it_before_releasing_handles(self):
        for expires in (False, True):
            with self.subTest(expires=expires):
                child = Mock(pid=42, _handle=8)
                child.stdout.fileno.return_value = 3
                child.stderr.fileno.return_value = 4
                child.wait.return_value = 0
                kernel = Mock()
                kernel.CreateJobObjectW.return_value = 23
                kernel.AssignProcessToJobObject.return_value = True
                output = {3: iter([b"agy 1.5.13", b""]), 4: iter([b""])}
                def read(fd):
                    kernel.AssignProcessToJobObject.assert_called_once_with(23, 8)
                    return None if expires else next(output[fd])
                with patch.object(sys, "platform", "win32"), patch.object(subprocess, "Popen", return_value=child), \
                     patch.object(windows, "read_available", side_effect=read), \
                     patch.object(windows, "api", return_value=Mock(kernel=kernel)):
                    if expires:
                        with self.assertRaises(subprocess.TimeoutExpired):
                            agy_cli._run_query(["fixture", "--version"], timeout=0, check=False)
                        kernel.TerminateJobObject.assert_called_once_with(23, 1)
                    else:
                        reply = agy_cli._run_query(["fixture", "--version"], timeout=2, check=False)
                        self.assertEqual((reply.returncode, reply.stdout, reply.stderr), (0, b"agy 1.5.13", b""))
                kernel.CloseHandle.assert_called_once_with(23)
                child.kill.assert_not_called()


_TREE_FIXTURE = """
import json, subprocess, sys, time
request = json.loads(sys.stdin.buffer.readline())
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                         stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr)
print(json.dumps({"jsonrpc":"2.0","id":request["id"],"result":{"pid":child.pid}}), flush=True)
if request["params"]["exit_on_eof"]:
    sys.stdin.buffer.read()
else:
    time.sleep(30)
"""


@unittest.skipUnless(sys.platform == "win32", "requires a native Windows process tree")
class NativeWindowsTreeTests(unittest.IsolatedAsyncioTestCase):
    async def test_acp_forced_shutdown_reaps_root_and_grandchild(self):
        if sys.platform != "win32":
            self.skipTest("requires a native Windows process tree")
        import _winapi
        for disable_job in (False, True):
            with self.subTest(taskkill_fallback=disable_job), tempfile.TemporaryDirectory() as directory:
                peer = acp.Peer(Mock(), Mock(), Mock())
                child_handle = None
                try:
                    assignment = patch.object(windows.ProcessJob, "assign", return_value=None) if disable_job else nullcontext()
                    with assignment:
                        await peer.start([sys.executable, "-u", "-c", _TREE_FIXTURE], Path(directory), None)
                    # With a job, let the root go first and keep a writer alive.
                    # Without one, taskkill must find the child through the live root.
                    response = await peer.request("fixture/start", {"exit_on_eof": peer.job is not None}, timeout=8)
                    access = windows.SYNCHRONIZE | 0x0001  # PROCESS_TERMINATE, only for fixture cleanup
                    child_handle = _winapi.OpenProcess(access, False, response["pid"])
                    self.assertEqual(_winapi.WaitForSingleObject(child_handle, 0), windows.WAIT_TIMEOUT)
                    await asyncio.wait_for(peer.close(timeout=0.3), 10)
                    self.assertIsNotNone(peer.process.returncode)
                    self.assertEqual(_winapi.WaitForSingleObject(child_handle, 5000), 0)
                    self.assertIsNone(peer.job)
                finally:
                    if child_handle is not None:
                        try:
                            if _winapi.WaitForSingleObject(child_handle, 0) == windows.WAIT_TIMEOUT:
                                _winapi.TerminateProcess(child_handle, 1)
                                _winapi.WaitForSingleObject(child_handle, 5000)
                        finally:
                            _winapi.CloseHandle(child_handle)
                    if peer.process is not None:
                        await asyncio.wait_for(peer.close(timeout=0.1), 10)
