"""Run subprocess trees inside a Windows Job Object with bounded I/O."""

from __future__ import annotations

import asyncio
import ctypes
import os
import subprocess
import sys
import tempfile
import threading
from contextlib import ExitStack
from pathlib import Path

MAX_OUTPUT_BYTES = 4 * 1024 * 1024  # 4 MiB cap per stream to prevent OOM
DEFAULT_ACTIVE_PROCESS_LIMIT = 64

if sys.platform == "win32":
    import _winapi
    import msvcrt
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _HANDLE = wintypes.HANDLE
    _kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel.CreateJobObjectW.restype = _HANDLE
    _kernel.AssignProcessToJobObject.argtypes = [_HANDLE, _HANDLE]
    _kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel.ResumeThread.argtypes = [_HANDLE]
    _kernel.ResumeThread.restype = wintypes.DWORD
    _kernel.TerminateJobObject.argtypes = [_HANDLE, wintypes.UINT]
    _kernel.TerminateJobObject.restype = wintypes.BOOL
    _kernel.SetInformationJobObject.argtypes = [
        _HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _kernel.SetInformationJobObject.restype = wintypes.BOOL
    _kernel.QueryInformationJobObject.argtypes = [
        _HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    _kernel.QueryInformationJobObject.restype = wintypes.BOOL
    _kernel.IsProcessInJob.argtypes = [
        _HANDLE,
        _HANDLE,
        ctypes.POINTER(wintypes.BOOL),
    ]
    _kernel.IsProcessInJob.restype = wintypes.BOOL

    _CREATE_SUSPENDED = 0x00000004
    _JOB_PROCESS_IDS = 3
    _JOB_EXTENDED_LIMIT_INFO = 9
    _JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _WAIT_QUERY_ACCESS = 0x00101000  # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    def _member_handles(job: int, handles: ExitStack) -> list[int]:
        """Open waitable handles for all processes currently inside the job."""
        capacity = 16
        while True:
            buf = ctypes.create_string_buffer(
                8 + capacity * ctypes.sizeof(ctypes.c_size_t)
            )
            if _kernel.QueryInformationJobObject(
                job,
                _JOB_PROCESS_IDS,
                buf,
                ctypes.sizeof(buf),
                None,
            ):
                break
            if ctypes.get_last_error() != 234:  # ERROR_MORE_DATA
                raise ctypes.WinError(ctypes.get_last_error())
            capacity *= 2

        count = wintypes.DWORD.from_buffer(buf, 4).value
        members: list[int] = []
        for pid in (ctypes.c_size_t * count).from_buffer(buf, 8):
            try:
                handle = _winapi.OpenProcess(_WAIT_QUERY_ACCESS, False, pid)
            except OSError as exc:
                # 87: already exited; 5: PID recycled by a protected process
                if exc.winerror in (5, 87):
                    continue
                raise
            handles.callback(_winapi.CloseHandle, handle)
            belongs = wintypes.BOOL()
            if not _kernel.IsProcessInJob(handle, job, ctypes.byref(belongs)):
                raise ctypes.WinError(ctypes.get_last_error())
            if belongs.value:
                members.append(handle)
        return members

    def _read_bounded(stream) -> bytes:
        stream.seek(0)
        return stream.read(MAX_OUTPUT_BYTES)

    def _run_job_sync(
        command: list[str],
        cwd: Path,
        env: dict[str, str],
        stdin_bytes: bytes | None,
        cancelled: threading.Event,
        max_processes: int,
    ) -> tuple[bytes, bytes, int]:
        if cancelled.is_set():
            return b"", b"", 1

        with ExitStack() as handles:
            job = _kernel.CreateJobObjectW(None, None)
            if not job:
                raise ctypes.WinError(ctypes.get_last_error())
            handles.callback(_winapi.CloseHandle, job)

            limits = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if max_processes > 0:
                flags |= _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                limits.BasicLimitInformation.ActiveProcessLimit = max_processes
            limits.BasicLimitInformation.LimitFlags = flags
            if not _kernel.SetInformationJobObject(
                job,
                _JOB_EXTENDED_LIMIT_INFO,
                ctypes.byref(limits),
                ctypes.sizeof(limits),
            ):
                raise ctypes.WinError(ctypes.get_last_error())

            stdout_tmp = handles.enter_context(tempfile.TemporaryFile())
            stderr_tmp = handles.enter_context(tempfile.TemporaryFile())
            if stdin_bytes is not None:
                stdin_tmp = handles.enter_context(tempfile.TemporaryFile())
                stdin_tmp.write(stdin_bytes)
                stdin_tmp.flush()
                stdin_tmp.seek(0)
            else:
                stdin_tmp = handles.enter_context(open(os.devnull, "rb"))

            with ExitStack() as inherit_scope:
                current = _winapi.GetCurrentProcess()
                inherit_handles: list[int] = []
                for f in (stdin_tmp, stdout_tmp, stderr_tmp):
                    dup = _winapi.DuplicateHandle(
                        current,
                        msvcrt.get_osfhandle(f.fileno()),
                        current,
                        0,
                        True,
                        _winapi.DUPLICATE_SAME_ACCESS,
                    )
                    inherit_scope.callback(_winapi.CloseHandle, dup)
                    inherit_handles.append(dup)

                startup = subprocess.STARTUPINFO(
                    dwFlags=subprocess.STARTF_USESTDHANDLES,
                    hStdInput=inherit_handles[0],
                    hStdOutput=inherit_handles[1],
                    hStdError=inherit_handles[2],
                    lpAttributeList={"handle_list": inherit_handles},
                )
                # Resolve .cmd/.bat explicitly via cmd.exe; pass lpApplicationName=None
                # so Win32 resolves standard executable paths cleanly.
                lower_cmd = command[0].lower()
                if lower_cmd.endswith((".cmd", ".bat")):
                    comspec = os.environ.get("COMSPEC", "cmd.exe")
                    cmdline = f'{subprocess.list2cmdline([comspec, "/d", "/s", "/c"])} "{subprocess.list2cmdline(command)}"'
                else:
                    cmdline = subprocess.list2cmdline(command)

                process, thread, _, _ = _winapi.CreateProcess(
                    None,
                    cmdline,
                    None,
                    None,
                    True,
                    _CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW,
                    env,
                    str(cwd),
                    startup,
                )

            handles.callback(_winapi.CloseHandle, process)
            handles.callback(_winapi.CloseHandle, thread)
            assigned = False
            exit_code = 1
            try:
                if not _kernel.AssignProcessToJobObject(job, process):
                    raise ctypes.WinError(ctypes.get_last_error())
                assigned = True
                if cancelled.is_set():
                    return b"", b"", 1
                if _kernel.ResumeThread(thread) == 0xFFFFFFFF:
                    raise ctypes.WinError(ctypes.get_last_error())
                while not cancelled.is_set():
                    if (
                        _winapi.WaitForSingleObject(process, 50)
                        == _winapi.WAIT_OBJECT_0
                    ):
                        exit_code = _winapi.GetExitCodeProcess(process)
                        break
            finally:
                if assigned:
                    members: list[int] = []
                    try:
                        members = _member_handles(job, handles)
                    finally:
                        _kernel.TerminateJobObject(job, 1)
                    extra = _member_handles(job, handles)
                    for handle in [*members, *extra]:
                        _winapi.WaitForSingleObject(handle, 5000)
                else:
                    _winapi.TerminateProcess(process, 1)
                _winapi.WaitForSingleObject(process, 5000)

            return _read_bounded(stdout_tmp), _read_bounded(stderr_tmp), int(exit_code)


async def run_in_windows_job(
    command: list[str],
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    stdin_bytes: bytes | None = None,
    cancel_event: threading.Event | None = None,
    max_processes: int = DEFAULT_ACTIVE_PROCESS_LIMIT,
) -> tuple[bytes, bytes, int]:
    """Execute ``command`` inside a Windows Job Object; kill entire tree on timeout/cancel."""
    if sys.platform != "win32":
        raise RuntimeError("run_in_windows_job is only supported on Windows")

    cancelled = cancel_event or threading.Event()
    worker = asyncio.get_running_loop().run_in_executor(
        None,
        _run_job_sync,
        command,
        cwd,
        env,
        stdin_bytes,
        cancelled,
        max_processes,
    )
    try:
        return await asyncio.wait_for(asyncio.shield(worker), timeout=timeout)
    except BaseException:
        cancelled.set()
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        raise


__all__ = ["DEFAULT_ACTIVE_PROCESS_LIMIT", "MAX_OUTPUT_BYTES", "run_in_windows_job"]
