"""Offline lifecycle probes shared by the baseline and its repair contract."""
import asyncio
import os
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from unittest.mock import patch

from antigravity_local_mcp.platforms import lock_file, process_running, unlock_file
from antigravity_local_mcp.process_identity import start_identity
from tests.helpers import Harness

FAULT_PEER = Path(__file__).resolve().parent / "fixtures" / "audit_lifecycle" / "fault_peer.py"


class LifecycleHarness(Harness):
    def files(self):
        super().files(agy_binary=str(FAULT_PEER))

    def trace(self, offset=0):
        """Pin dispatches in wire order independent of read-only version probes."""
        calls = []
        for item in self.native()[offset:]:
            if item.get("method") == "session/prompt":
                calls.append(("session/prompt", item["params"]["prompt"][0]["text"]))
            elif item.get("event") == "user":
                calls.append(("user", item["message"]["content"]))
            elif "argv" in item:
                if item["argv"] != ["--version"]:
                    calls.append(item["argv"])
            else:
                calls.append(item.get("method", item))
        return calls

    async def wait_until(self, condition):
        async with asyncio.timeout(8), self.service.condition:
            await self.service.condition.wait_for(condition)

    @asynccontextmanager
    async def task_with_helper(self):
        guard = self.root / "guard"
        with guard.open("x+b") as lock:
            lock_file(lock.fileno())
            with patch.dict(os.environ, FAKE_AGY_AUDIT_FAULT="independent_stdio", FAKE_AGY_AUDIT_GUARD=str(guard)):
                task = await self.start("#fake:subagent")
            pid = int(guard.with_suffix(".pid").read_text(encoding="ascii"))
            identity = start_identity(pid)
            self.assertIsNotNone(identity)

            def alive():
                if not process_running(pid):
                    return False
                current = start_identity(pid)
                if current is None:
                    self.assertFalse(process_running(pid), "Lost the live helper's creation identity")
                return current == identity

            try:
                self.assertTrue(alive())
                yield task["task_id"], alive
            finally:
                unlock_file(lock.fileno())
                async with asyncio.timeout(8):
                    while await self.service.workers.run(alive):
                        pass

    @contextmanager
    def fail_first_artifact(self):
        original = self.store.artifact
        failed = False

        def write(*args, **kwargs):
            nonlocal failed
            if not failed:
                failed = True
                raise OSError("synthetic transient artifact failure")
            return original(*args, **kwargs)

        with patch.object(self.store, "artifact", write):
            yield
        self.assertTrue(failed, "The synthetic artifact fault did not fire")
