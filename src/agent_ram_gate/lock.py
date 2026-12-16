"""Kamer96 | v0.1.0 | Local interprocess mutex for gate transactions.

Use 'with FileLock(path)'. Writes a temporary exclusive owner marker and
a persistent .guard file. Never delete the guard while clients are running.
Only local filesystems and a shared PID namespace are supported.
"""

from __future__ import annotations

import errno
import json
import os
import time
from pathlib import Path

if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel.OpenProcess.restype = wintypes.HANDLE
    _kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel.WaitForSingleObject.restype = wintypes.DWORD
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel.CloseHandle.restype = wintypes.BOOL
else:
    import fcntl


def pid_alive(pid: int) -> bool:
    """Treat inaccessible processes as alive. A zero signal is unsafe on Windows."""
    if type(pid) is not int or not 0 < pid <= 0x7FFFFFFF:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        handle = _kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER
        try:
            return _kernel.WaitForSingleObject(handle, 0) != 0
        finally:
            _kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _try_guard(fd: int) -> bool:
    # Serializing stale recovery prevents two cleaners deleting each other's
    # freshly created lock. The kernel drops this guard even on process death.
    try:
        if os.name == "nt":
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise
        return False
    return True


class FileLock:
    def __init__(self, path: Path, timeout: float = 5, stale_sec: float = 30):
        self.path = Path(path)
        self.timeout = timeout
        self.stale_sec = stale_sec
        self._fd: int | None = None

    def _stale(self) -> bool:
        try:
            owner = json.loads(self.path.read_bytes())
            if isinstance(owner, dict) and isinstance(owner.get("pid"), int):
                if not pid_alive(owner["pid"]):
                    return True
        except (ValueError, UnicodeError):
            pass
        return time.time() - self.path.stat().st_mtime >= self.stale_sec

    def _claim(self) -> bool:
        fd = os.open(str(self.path) + ".guard", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if not _try_guard(fd):
                return False
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            try:
                marker = os.open(self.path, flags, 0o600)
            except FileExistsError:
                if not self._stale():
                    return False
                self.path.unlink()
                marker = os.open(self.path, flags, 0o600)
            try:
                os.write(marker, json.dumps({"pid": os.getpid(), "time": time.time()}).encode())
            finally:
                os.close(marker)
            self._fd = fd
            return True
        finally:
            if self._fd is None:
                os.close(fd)

    def __enter__(self) -> FileLock:
        if self._fd is not None:
            raise RuntimeError("FileLock is not reentrant")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        deadline = time.monotonic() + self.timeout
        while not self._claim():
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("state lock busy, retry shortly")
            time.sleep(min(left, 0.002 + os.urandom(1)[0] / 25000))
        return self

    def __exit__(self, *exc) -> None:
        assert self._fd is not None
        try:
            self.path.unlink(missing_ok=True)
        finally:
            os.close(self._fd)
            self._fd = None
