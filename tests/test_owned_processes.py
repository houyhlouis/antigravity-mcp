"""Owned ACP process lifetime tests. All programs and lock files belong to the test."""
import asyncio
import os
import select
import signal
import sys
import tempfile
import unittest
from contextlib import ExitStack, asynccontextmanager, contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from antigravity_local_mcp import acp, platforms, windows
from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.process_identity import start_identity


# Both fixture processes always unblock when the test releases the guard.
_HOLD = """
import sys
with open(sys.argv[1], "r+b") as guard:
    if sys.platform == "win32":
        import msvcrt
        msvcrt.locking(guard.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl
        fcntl.flock(guard, fcntl.LOCK_EX)
"""
_ROOT = """
import json, subprocess, sys
request = json.loads(sys.stdin.buffer.readline())
mode = request["params"]["mode"]
stream = None if mode == "inherited" else subprocess.DEVNULL
child = subprocess.Popen([sys.executable, "-B", "-c", sys.argv[2], sys.argv[1]],
                         stdin=subprocess.DEVNULL, stdout=stream, stderr=stream)
def reply(result):
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
reply({"pid": child.pid})
if mode == "timeout":
    exec(sys.argv[2])
else:
    for line in sys.stdin.buffer:
        request = json.loads(line)
        if request["method"] == "fixture/exit":
            sys.exit(17)
        reply({})
"""


@contextmanager
def retained_liveness(pid):
    """Keep a reference to the fixture helper across the ownership boundary."""
    if sys.platform == "win32":
        import _winapi
        handle = _winapi.OpenProcess(windows.SYNCHRONIZE, False, pid)
        try:
            yield lambda: _winapi.WaitForSingleObject(handle, 0) == windows.WAIT_TIMEOUT
        finally:
            _winapi.CloseHandle(handle)
        return
    if sys.platform.startswith("linux"):
        try:
            fd = os.pidfd_open(pid)
        except (AttributeError, OSError):
            pass
        else:
            try:
                yield lambda: not select.select([fd], [], [], 0)[0]
            finally:
                os.close(fd)
            return
    identity = start_identity(pid)
    if identity is None:
        raise AssertionError("Fixture process has no creation identity")
    yield lambda: platforms.process_running(pid) and start_identity(pid) == identity


class OwnedPeerTests(unittest.IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def owned(self, mode):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "guard"
            with path.open("x+b") as guard, ExitStack() as handles:
                platforms.lock_file(guard.fileno())
                exits = []
                alive = lambda: None
                def exited(code):
                    exits.append((code, alive()))
                peer = acp.Peer(Mock(), exited, Mock())
                try:
                    await peer.start([sys.executable, "-B", "-c", _ROOT, str(path), _HOLD],
                                     directory, Path(directory) / "log")
                    if sys.platform == "win32":
                        self.assertIsNotNone(peer.job, "Expected an assigned native Job Object")
                        self.assertTrue(platforms.job_running(peer.job_name))
                    pid = (await peer.request("fixture/start", {"mode": mode}, timeout=8))["pid"]
                    alive = handles.enter_context(retained_liveness(pid))
                    self.assertTrue(alive())
                    yield peer, exits, alive
                finally:
                    platforms.unlock_file(guard.fileno())
                    if peer.process:
                        await asyncio.wait_for(peer.close(timeout=0.1), 10)
                    async with asyncio.timeout(8):
                        while await asyncio.to_thread(alive):
                            pass

    async def test_graceful_shutdown_empties_group_before_exit_callback(self):
        for mode in ("independent", "inherited"):
            with self.subTest(mode=mode):
                async with self.owned(mode) as (peer, exits, alive):
                    self.assertEqual(await peer.request("session/close", {}), {})
                    await asyncio.wait_for(peer.close(timeout=3), 8)
                    self.assertEqual(peer.process.returncode, 0)
                    self.assertFalse(alive())
                    self.assertEqual(exits, [(0, False)])
                    self.assertTrue(peer.cleanup_confirmed)
                    if sys.platform == "win32":
                        self.assertFalse(platforms.job_running(peer.job_name))
                    self.assertTrue(peer.reader.done() and peer.stderr.done())
                    await peer.close(force=True)
                    self.assertEqual(exits, [(0, False)])

    async def test_unsolicited_exit_empties_group_before_disconnection(self):
        async with self.owned("independent") as (peer, exits, alive):
            with self.assertRaises(BridgeError) as error:
                await peer.request("fixture/exit", {})
            self.assertTrue(error.exception.uncertain)
            self.assertFalse(alive())
            self.assertEqual(exits, [(17, False)])
            self.assertTrue(peer.cleanup_confirmed)
            await asyncio.wait_for(asyncio.shield(peer.finished), 2)

    async def test_timeout_stops_both_processes(self):
        async with self.owned("timeout") as (peer, exits, alive):
            await asyncio.wait_for(peer.close(timeout=0), 8)
            self.assertNotIn(peer.process.returncode, (None, 0))
            self.assertFalse(alive())
            self.assertEqual(exits, [(peer.process.returncode, False)])
            self.assertTrue(peer.cleanup_confirmed)

    async def test_startup_rollback_failure_keeps_process_for_retry(self):
        peer = acp.Peer(Mock(), Mock(), Mock())
        with tempfile.TemporaryDirectory() as directory:
            try:
                with patch.object(peer, "_read", Mock(side_effect=RuntimeError("fixture setup failure"))), \
                     patch.object(acp, "terminate_tree", side_effect=OSError("fixture stop failure")), \
                     self.assertRaisesRegex(BridgeError, "fixture stop failure"):
                    await peer.start([sys.executable, "-B", "-c", "import sys; sys.stdin.read()"], directory, None)
                self.assertFalse(peer.cleanup_confirmed)
                self.assertIsNotNone(peer.process)
                self.assertIsNone(peer.process.returncode)
            finally:
                await asyncio.wait_for(peer.close(force=True), 8)
            self.assertTrue(peer.cleanup_confirmed)
            self.assertIsNotNone(peer.process.returncode)

    async def test_cancelling_one_caller_does_not_cancel_or_duplicate_cleanup(self):
        async with self.owned("timeout") as (peer, exits, alive):
            started, proceed = asyncio.Event(), asyncio.Event()
            terminate = acp.terminate_tree
            async def gated(*args, **kwargs):
                started.set()
                await proceed.wait()
                await terminate(*args, **kwargs)
            with patch.object(acp, "terminate_tree", side_effect=gated) as cleanup:
                waiter = asyncio.create_task(peer.close(force=True))
                try:
                    await asyncio.wait_for(started.wait(), 3)
                    waiter.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await waiter
                    self.assertFalse(peer.cleanup_confirmed)
                    self.assertEqual(exits, [])
                    self.assertTrue(alive())
                finally:
                    proceed.set()
                await asyncio.wait_for(peer.close(force=True), 8)
                cleanup.assert_awaited_once()
            self.assertEqual(exits, [(peer.process.returncode, False)])
            self.assertTrue(peer.cleanup_confirmed)

    @unittest.skipIf(sys.platform == "win32", "POSIX process groups")
    async def test_failed_group_cleanup_is_visible_and_retryable(self):
        async with self.owned("independent") as (peer, exits, alive):
            with patch.object(os, "killpg", side_effect=PermissionError()), self.assertRaises(BridgeError) as error:
                await peer.close()
            self.assertTrue(error.exception.uncertain)
            self.assertFalse(peer.cleanup_confirmed)
            self.assertTrue(alive())
            self.assertEqual(exits, [(0, True)])
            await peer.close()
            self.assertTrue(peer.cleanup_confirmed)
            self.assertFalse(alive())
            self.assertEqual(exits, [(0, True), (0, False)])
            with patch.object(os, "killpg") as signal_group:
                await peer.close(force=True)
                signal_group.assert_not_called()


@unittest.skipIf(sys.platform == "win32", "POSIX process groups")
class GroupIdentityTests(unittest.TestCase):
    def test_reject_invalid_or_broker_group_before_any_probe(self):
        with patch.object(os, "killpg") as group, patch.object(os, "kill") as process:
            for pid in (True, -1, 0, 1, 2**32, "42", os.getpgrp()):
                with self.subTest(pid=pid), self.assertRaises(OSError):
                    platforms.kill_owned_group(pid, root_exited=True)
            group.assert_not_called()
            process.assert_not_called()

    def test_never_signal_a_recycled_root(self):
        pid = os.getpgrp() + 1
        with patch.object(os, "killpg") as group, patch.object(os, "kill") as probe:
            self.assertFalse(platforms.kill_owned_group(pid, root_exited=True))
            probe.assert_called_once_with(pid, 0)
            probe.side_effect = PermissionError()
            with self.assertRaises(PermissionError):
                platforms.kill_owned_group(pid, root_exited=True)
            group.assert_not_called()
        with patch.object(os, "killpg") as group, patch.object(os, "kill", side_effect=ProcessLookupError()):
            platforms.kill_owned_group(pid, root_exited=True)
            group.assert_called_once_with(pid, signal.SIGKILL)

    def test_previous_group_probe_only_checks_existence(self):
        pid = os.getpgrp() + 1
        with patch.object(os, "killpg", side_effect=ProcessLookupError()) as probe:
            self.assertFalse(platforms.group_running(pid))
            probe.assert_called_once_with(pid, 0)
