"""Own a Win32 child through its creation handle, and retain its job through cleanup."""
import asyncio
import ctypes
import os
import re
import secrets
import subprocess
import sys
from ctypes import wintypes as w
from pathlib import Path

_NAME_PREFIX = "Global\\AntigravityMCP.Job.v1."
_KILL_ON_JOB_CLOSE = 0x2000
_QUERY = 0x0004
_ALREADY_EXISTS, _FILE_NOT_FOUND = 183, 2
_MORE_DATA = 234


def bind_jobs(kernel, bind):
    bind(kernel, "CreateJobObjectW", [ctypes.c_void_p, w.LPCWSTR], w.HANDLE)
    bind(kernel, "OpenJobObjectW", [w.DWORD, w.BOOL, w.LPCWSTR], w.HANDLE)
    bind(kernel, "AssignProcessToJobObject", [w.HANDLE, w.HANDLE], w.BOOL)
    bind(kernel, "IsProcessInJob", [w.HANDLE, w.HANDLE, ctypes.POINTER(w.BOOL)], w.BOOL)
    bind(kernel, "TerminateJobObject", [w.HANDLE, w.UINT], w.BOOL)
    bind(kernel, "SetInformationJobObject", [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD], w.BOOL)
    bind(kernel, "QueryInformationJobObject", [w.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                               w.DWORD, ctypes.POINTER(w.DWORD)], w.BOOL)


class _Accounting(ctypes.Structure):
    # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION, with four LARGE_INTEGER times.
    _fields_ = [("times", ctypes.c_int64 * 4), ("page_faults", ctypes.c_uint32),
                ("total", ctypes.c_uint32), ("active", ctypes.c_uint32), ("terminated", ctypes.c_uint32)]


class _BasicLimits(ctypes.Structure):
    _fields_ = [("times", ctypes.c_int64 * 2), ("flags", ctypes.c_uint32),
                ("working_sets", ctypes.c_size_t * 2), ("active", ctypes.c_uint32),
                ("affinity", ctypes.c_size_t), ("priority", ctypes.c_uint32), ("scheduling", ctypes.c_uint32)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("basic", _BasicLimits), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


def _recoverable_job(api):
    """Create a private, non-inheritable job with a lifetime a new broker can check."""
    from .windows import last_error
    kernel = api.kernel
    name = _NAME_PREFIX + secrets.token_hex(16)
    handle = None
    try:
        # Protected DACL for this account and SYSTEM. Never adopt, set limits
        # on, or add a child to a pre-existing object, even on name collision.
        with api.descriptor() as attrs:
            handle = kernel.CreateJobObjectW(ctypes.byref(attrs), name)
            if not handle or last_error() == _ALREADY_EXISTS:
                return None
        # JobObjectExtendedLimitInformation = 9. The name of a temporary
        # kernel object alone need not survive closure of the last handle.
        limits = _ExtendedLimits()
        limits.basic.flags = _KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            return None
        observed = _ExtendedLimits()
        if not kernel.QueryInformationJobObject(handle, 9, ctypes.byref(observed), ctypes.sizeof(observed), None):
            return None
        if not observed.basic.flags & _KILL_ON_JOB_CLOSE:
            return None
        owned, handle = handle, None
        return owned, name
    except OSError:
        return None
    finally:
        if handle:
            kernel.CloseHandle(handle)


def job_running(name):
    """Read-only restart check. Only verified kill-on-close jobs have a recorded name."""
    if sys.platform != "win32" or not isinstance(name, str) or not re.fullmatch(
            re.escape(_NAME_PREFIX) + "[0-9a-f]{32}", name):
        raise OSError("No verifiable Windows job identity")
    from .windows import api, last_error
    kernel = api().kernel
    handle = kernel.OpenJobObjectW(_QUERY, False, name)
    if not handle:
        if last_error() == _FILE_NOT_FOUND:
            return False
        raise OSError("Cannot inspect the previous Windows job")
    try:
        return bool(_accounting(kernel, handle).active)
    finally:
        kernel.CloseHandle(handle)


def _accounting(kernel, handle):
    # JobObjectBasicAccountingInformation = 1.
    info = _Accounting()
    if not handle or not kernel.QueryInformationJobObject(handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
        raise OSError("Cannot check the Windows job's active process count")
    return info


def _member_ids(kernel, handle):
    """JobObjectBasicProcessIdList = 3, including members of nested jobs."""
    from .windows import last_error
    capacity = 16
    while capacity <= 65536:
        class Members(ctypes.Structure):
            _fields_ = [("assigned", ctypes.c_uint32), ("count", ctypes.c_uint32),
                        ("ids", ctypes.c_size_t * capacity)]
        members = Members()
        if kernel.QueryInformationJobObject(handle, 3, ctypes.byref(members), ctypes.sizeof(members), None):
            if members.assigned == members.count <= capacity:
                return members.ids[:members.count]
        elif last_error() != _MORE_DATA:
            break
        capacity = max(capacity * 2, members.assigned)
    raise OSError("Cannot enumerate all Windows job members")


class ProcessJob:
    """A job owned by the bridge, assigned using the child's creation handle."""

    def __init__(self, kernel, handle, name=None):
        self.kernel = kernel
        self.handle = handle
        self.name = name
        self._members = {}
        self._total = self._snapshot_error = self._required = None

    @classmethod
    def assign(cls, process, *, recoverable=False):
        if sys.platform != "win32":
            raise OSError("Win32 jobs require Windows")
        from .windows import api
        # subprocess.Popen owns this handle. Never reopen a possibly recycled PID.
        root = getattr(process, "_handle", None)
        if root is None:
            return None
        try:
            native = api()
            kernel = native.kernel
            named = _recoverable_job(native) if recoverable else None
            # An unnamed job can still be supervised by the current broker.
            handle, name = named or (kernel.CreateJobObjectW(None, None), None)
        except OSError:
            return None
        if not handle:
            return None
        try:
            if kernel.AssignProcessToJobObject(handle, int(root)):
                job = cls(kernel, handle, name)
                handle = None  # Ownership passes to the session.
                return job
        except OSError:
            pass
        finally:
            if handle:
                kernel.CloseHandle(handle)
        return None

    def _retain_members(self, listed):
        from .windows import PROCESS_QUERY_LIMITED_INFORMATION, SYNCHRONIZE
        for pid in listed:
            if pid in self._members:
                continue
            # The list can race exit and PID reuse. Only retain read-only
            # handles whose membership in this exact job can be verified.
            process = self.kernel.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if process:
                try:
                    member = w.BOOL()
                    if self.kernel.IsProcessInJob(process, self.handle, ctypes.byref(member)) and member.value:
                        self._members[pid] = process
                        if self._total is not None:
                            self._total += 1
                        continue
                finally:
                    if pid not in self._members:
                        self.kernel.CloseHandle(process)
        if any(pid not in self._members for pid in listed):
            raise OSError("Cannot retain a Windows job member for exit verification")

    def _snapshot(self):
        # Retry a transient query error, a vanished PID or a launch during
        # enumeration before termination can remove the evidence.
        for _ in range(3):
            try:
                before = _accounting(self.kernel, self.handle)
                listed = _member_ids(self.kernel, self.handle)
                if (self._snapshot_error is None and self._total is None
                        and 0 < before.active == len(set(listed)) <= before.total):
                    self._required = (before.total, set(listed))
                self._retain_members(listed)
                if self._total is None:
                    if _accounting(self.kernel, self.handle).total != before.total:
                        raise OSError("Windows job membership changed during inspection")
                    if self._snapshot_error is not None:
                        # An earlier stop may already have removed evidence.
                        # Require verified handles for every lifetime member,
                        # or every original active member with no later joins.
                        complete = 0 < before.total == len(self._members)
                        if self._required is not None:
                            total, required = self._required
                            if not required.issubset(self._members):
                                return
                            complete = complete or total == before.total
                        if not complete:
                            return
                        self._snapshot_error = None
                    self._total = before.total
                return
            except OSError as exc:
                error = str(exc)
        if self._total is None:
            # Still stop the job. A later empty list cannot recover lost proof.
            self._snapshot_error = error

    def kill(self):
        if not self.handle:
            return False
        # TerminateJobObject initiates asynchronous termination. Job accounting
        # can already be empty while a helper's process handle is unsignalled.
        self._snapshot()
        try:
            return bool(self.kernel.TerminateJobObject(self.handle, 1))
        except OSError:
            return False

    def running(self):
        from .windows import WAIT_TIMEOUT
        if self._snapshot_error is not None:
            self._snapshot()
        for pid, process in self._members.items():
            if process is None:
                continue
            status = self.kernel.WaitForSingleObject(process, 0)
            if status == WAIT_TIMEOUT:
                continue
            if status != 0:
                raise OSError("Cannot verify exit of a Windows job member")
            self.kernel.CloseHandle(process)
            self._members[pid] = None
        if self._snapshot_error is not None:
            raise OSError(self._snapshot_error)
        info = _accounting(self.kernel, self.handle)
        if self._total is not None and info.total != self._total:
            # A last-moment launch is safe to account for only if we can
            # still pin every additional process by its own job membership.
            self._retain_members(_member_ids(self.kernel, self.handle))
            if info.total != self._total:
                raise OSError("Windows job membership changed during termination")
        return bool(info.active or any(self._members.values()))

    def close(self):
        for process in self._members.values():
            if process is not None:
                self.kernel.CloseHandle(process)
        self._members.clear()
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def taskkill_argv(pid):
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    return [str(system / "taskkill.exe"), "/T", "/F", "/PID", str(pid)]


async def stop_tree(process, job, transport):
    """Use the assigned job first. Only a live, owned root can be given to taskkill."""
    if job is not None and await asyncio.to_thread(job.kill):
        return
    # Keep the original Popen handle alive through taskkill. Its poll can
    # observe exit before the asyncio transport receives its callback.
    root = transport.get_extra_info("subprocess") if transport is not None else None
    if process.returncode is not None or (root is not None and root.poll() is not None):
        raise OSError("The Windows job is unavailable and the root has exited. Cannot use taskkill")
    from .platforms import child_process_options
    failure = None
    try:
        killer = await asyncio.create_subprocess_exec(*taskkill_argv(process.pid), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **child_process_options())
        try:
            code = await asyncio.wait_for(killer.wait(), 5)
        finally:
            if killer.returncode is None:
                try:
                    killer.kill()
                except ProcessLookupError:
                    pass
                await asyncio.wait_for(killer.wait(), 1)
        if code != 0:
            failure = f"taskkill exited with code {code}"
    except TimeoutError:
        failure = "taskkill timed out"
    except OSError:
        failure = "Could not run taskkill"
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            except OSError as exc:
                raise OSError(f"{failure or 'taskkill finished'}. Could not stop the root process") from exc
    if failure:
        raise OSError(failure)


def terminate_popen_tree(process, job):
    """Stop a Popen tree. Return a diagnostic if termination was not established."""
    if sys.platform != "win32":
        raise OSError("Win32 tree termination requires Windows")
    if job is not None and job.kill():
        return None
    if process.poll() is not None:
        return "The Windows job is unavailable and the root has exited. Cannot use taskkill"
    failure = None
    try:
        result = subprocess.run(taskkill_argv(process.pid), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode != 0:
            failure = f"taskkill exited with code {result.returncode}"
    except subprocess.TimeoutExpired:
        failure = "taskkill timed out"
    except OSError:
        failure = "Could not run taskkill"
    if process.poll() is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        except OSError:
            return f"{failure or 'taskkill finished'}. Could not stop the root process"
    return failure
