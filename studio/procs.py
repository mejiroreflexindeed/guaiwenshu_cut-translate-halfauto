"""Child processes that cannot outlive this program.

The recogniser, the translation server and FFmpeg are put into one Windows job object that is closed when this
process ends — however it ends (closed window, crash, killed from the task manager). Without it a model server
could stay behind holding the graphics memory.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys

_job = None


def _create_job():
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                         "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        return None
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):    # 9 = JobObjectExtendedLimitInformation
        return None
    return kernel, handle


def adopt(process: subprocess.Popen) -> subprocess.Popen:
    """Tie a started child to this program's lifetime. Harmless where job objects are not available."""
    global _job
    if sys.platform != "win32":
        return process
    try:
        if _job is None:
            _job = _create_job() or False
        if _job:
            kernel, handle = _job
            kernel.AssignProcessToJobObject(handle, int(process._handle))      # noqa: SLF001 - the Win32 handle Popen holds
    except Exception:  # noqa: BLE001 - the child still runs; it is only not tied to us
        pass
    return process
