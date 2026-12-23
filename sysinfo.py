"""System numbers for the panel and the measurement script. Standard library only (Windows)."""
import ctypes
import shutil
import subprocess
import time

NO_WINDOW = 0x08000000


class _MemStatus(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _FileTime(ctypes.Structure):
    _fields_ = [("lo", ctypes.c_ulong), ("hi", ctypes.c_ulong)]


def ram():
    """(total_gb, used_gb)"""
    status = _MemStatus()
    status.dwLength = ctypes.sizeof(status)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    total = status.ullTotalPhys / 2**30
    return round(total, 1), round(total - status.ullAvailPhys / 2**30, 1)


def _cpu_times():
    idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
    ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
    value = lambda ft: (ft.hi << 32) | ft.lo
    return value(idle), value(kernel) + value(user)


_last_cpu = _cpu_times()


def cpu_percent():
    """CPU use since the previous call, all cores."""
    global _last_cpu
    now = _cpu_times()
    idle = now[0] - _last_cpu[0]
    total = now[1] - _last_cpu[1]
    _last_cpu = now
    if total <= 0:
        return 0.0
    return round(100.0 * (total - idle) / total, 1)


def gpu():
    """dict with total_gb, used_gb, util, temp, watts; None if nvidia-smi is missing."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total,memory.used,utilization.gpu,temperature.gpu,power.draw",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW).stdout.strip().splitlines()[0]
        total, used, util, temp, watts = [part.strip() for part in out.split(",")]
        return {"total_gb": round(float(total) / 1024, 1), "used_gb": round(float(used) / 1024, 1),
                "util": float(util), "temp": float(temp), "watts": float(watts)}
    except Exception:
        return None


def disk(path="D:\\"):
    usage = shutil.disk_usage(path)
    return {"total_gb": round(usage.total / 2**30), "free_gb": round(usage.free / 2**30)}


def process_ram_gb(pids):
    """Working set of the given process ids, in GB (0 for any that are gone)."""
    if not pids:
        return {}
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-Process -Id " + ",".join(str(p) for p in pids) +
             " -ErrorAction SilentlyContinue | ForEach-Object { \"$($_.Id) $($_.WorkingSet64)\" }"],
            capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW).stdout
        result = {}
        for line in out.split("\n"):
            parts = line.split()
            if len(parts) == 2:
                result[int(parts[0])] = round(int(parts[1]) / 2**30, 2)
        return result
    except Exception:
        return {}


def process_image(pid):
    """Lower-case file name of the program running as `pid` ('llama-server.exe'), or None if it has ended."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:  # 259 = still running
            return None
        size = ctypes.c_ulong(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        kernel32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p,
                                                        ctypes.POINTER(ctypes.c_ulong)]
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    finally:
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle(handle)


def snapshot():
    total, used = ram()
    return {"time": time.time(), "gpu": gpu(), "ram": {"total_gb": total, "used_gb": used},
            "cpu": cpu_percent(), "disk": disk()}


if __name__ == "__main__":
    import json
    cpu_percent()
    time.sleep(0.5)
    print(json.dumps(snapshot(), indent=2))
