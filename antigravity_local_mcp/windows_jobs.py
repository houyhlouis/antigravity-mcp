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


def bind_jobs(kernel, bind):
    bind(kernel, "CreateJobObjectW", [ctypes.c_void_p, w.LPCWSTR], w.HANDLE)
    bind(kernel, "OpenJobObjectW", [w.DWORD, w.BOOL, w.LPCWSTR], w.HANDLE)
    bind(kernel, "AssignProcessToJobObject", [w.HANDLE, w.HANDLE], w.BOOL)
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
        return _active_processes(kernel, handle)
    finally:
        kernel.CloseHandle(handle)


def _active_processes(kernel, handle):
    # JobObjectBasicAccountingInformation = 1. TerminateJobObject alone
    # does not tell us when every process in the job has exited.
    info = _Accounting()
    if not handle or not kernel.QueryInformationJobObject(handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
        raise OSError("Cannot check the Windows job's active process count")
    return bool(info.active)


class ProcessJob:
    """A job owned by the bridge, assigned using the child's creation handle."""

    def __init__(self, kernel, handle, name=None):
        self.kernel = kernel
        self.handle = handle
        self.name = name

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

    def kill(self):
        try:
            return bool(self.handle and self.kernel.TerminateJobObject(self.handle, 1))
        except OSError:
            return False

    def running(self):
        return _active_processes(self.kernel, self.handle)

    def close(self):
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
