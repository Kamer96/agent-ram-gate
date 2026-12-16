"""Read-only, standard-library memory probes. Call get_backend().snapshot().

OS counters are bytes, KiB or pages. Public *_gb values are always GiB.
Kamer96, v0.1.0. No user identifiers, command lines or paths are collected.
"""

from __future__ import annotations

import math
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Protocol

_GIB = 1 << 30


@dataclass(frozen=True)
class MemorySnapshot:
    """Effective memory plus optional host and runtime diagnostics."""

    total_gb: float
    available_gb: float
    physical_total_gb: float | None = None
    physical_available_gb: float | None = None
    cgroup_limit_gb: float | None = None
    cgroup_current_gb: float | None = None
    commit_limit_gb: float | None = None
    commit_used_gb: float | None = None
    platform: str = "mock"
    is_wsl: bool = False
    is_docker: bool = False
    memory_free_percent: float | None = None

    def __post_init__(self) -> None:
        if not math.isfinite(self.total_gb) or self.total_gb <= 0:
            raise ValueError("Memory total must be positive and finite")
        if not 0 <= self.available_gb <= self.total_gb:
            raise ValueError("Memory available must be between zero and total")

    @property
    def used_gb(self) -> float:
        return self.total_gb - self.available_gb


class MemoryBackend(Protocol):
    def snapshot(self) -> MemorySnapshot: ...


@dataclass
class MockMemoryBackend:
    """Mutable counters for simulations. No operating-system calls."""

    total_gb: float = 16.0
    available_gb: float = 12.0

    def snapshot(self) -> MemorySnapshot:
        return MemorySnapshot(self.total_gb, self.available_gb)


@cache
def _windows_record():
    # Reuse the type so ctypes' pointer cache stays bounded in long-lived hosts.
    import ctypes

    class MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_uint32),
            ("dwMemoryLoad", ctypes.c_uint32),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    return MemoryStatusEx


class WindowsMemoryBackend:
    def __init__(self) -> None:
        import ctypes

        self._status = _windows_record()
        query = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
        query.argtypes = [ctypes.POINTER(self._status)]
        query.restype = ctypes.c_int
        self._query = query

    def snapshot(self) -> MemorySnapshot:
        import ctypes

        status = self._status()
        status.dwLength = ctypes.sizeof(status)
        if not self._query(ctypes.byref(status)):
            raise ctypes.WinError(ctypes.get_last_error())
        total, available = status.ullTotalPhys / _GIB, status.ullAvailPhys / _GIB
        # Windows reports the commit budget separately from physical memory.
        limit = status.ullTotalPageFile
        return MemorySnapshot(
            total,
            available,
            physical_total_gb=total,
            physical_available_gb=available,
            commit_limit_gb=limit / _GIB,
            commit_used_gb=(limit - status.ullAvailPageFile) / _GIB,
            platform="windows",
        )


def parse_meminfo(text: str) -> tuple[int, int]:
    """Return Linux host total and available bytes from /proc/meminfo."""
    counters = {}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        fields = value.split()
        if len(fields) == 2 and fields[1] == "kB":
            counters[key] = int(fields[0]) * 1024
    try:
        total = counters["MemTotal"]
        if "MemAvailable" in counters:
            return total, counters["MemAvailable"]
        # A conservative fallback for kernels predating MemAvailable.
        return total, counters["MemFree"]
    except KeyError as exc:
        raise ValueError("Missing Linux memory counters") from exc


def _read_optional(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except FileNotFoundError:
        return ""


def _cgroup_limits(root: Path, membership: str) -> Iterator[tuple[int, int]]:
    """Yield every visible finite cgroup v2 budget, including ancestors."""
    directory = root
    for line in membership.splitlines():
        if line.startswith("0::/"):
            parts = PurePosixPath(line[3:]).parts[1:]
            # A container's cgroup namespace can start below the host root.
            candidate = root.joinpath(*parts)
            if ".." not in candidate.parts and candidate.is_relative_to(root):
                directory = candidate
            break
    while True:
        maximum = _read_optional(directory / "memory.max")
        if maximum and maximum != "max":
            limit = int(maximum)
            current = int((directory / "memory.current").read_text(encoding="ascii"))
            if limit <= 0 or current < 0:
                raise ValueError("Invalid cgroup v2 memory counters")
            yield limit, current
        if directory == root:
            break
        directory = directory.parent


@dataclass
class LinuxMemoryBackend:
    proc: Path = Path("/proc")
    cgroup: Path = Path("/sys/fs/cgroup")
    docker_marker: Path = Path("/.dockerenv")

    def snapshot(self) -> MemorySnapshot:
        total, available = parse_meminfo((self.proc / "meminfo").read_text(encoding="ascii"))
        membership = _read_optional(self.proc / "self/cgroup")
        release = _read_optional(self.proc / "sys/kernel/osrelease").lower()
        limits = list(_cgroup_limits(self.cgroup, membership))
        # A sibling can consume the parent's headroom even if our own limit
        # is much smaller. Check both the smallest limit and tightest margin.
        effective = total
        spare = available
        limit_gb = current_gb = None
        if limits:
            limit, current = min(limits, key=lambda pair: pair[0])
            limit_gb, current_gb = limit / _GIB, current / _GIB
            effective = min(total, limit)
            spare = min(available, min(max(0, cap - used) for cap, used in limits))
        return MemorySnapshot(
            effective / _GIB,
            spare / _GIB,
            physical_total_gb=total / _GIB,
            physical_available_gb=available / _GIB,
            cgroup_limit_gb=limit_gb,
            cgroup_current_gb=current_gb,
            platform="linux",
            is_docker=self.docker_marker.exists() or "docker" in membership,
            is_wsl="microsoft" in release or "WSL_INTEROP" in os.environ,
        )


def parse_vm_stat(text: str) -> int:
    """Estimate reclaimable bytes using the page size reported by macOS."""
    import re

    match = re.search(r"page size of[ \t]+(\d+)[ \t]+bytes", text)
    if not match or int(match[1]) <= 0:
        raise ValueError("Missing vm_stat page size")
    pages = {
        key: int(count)
        for key, count in re.findall(r"^[ \t]*Pages (\w+):[ \t]*(\d+)", text, re.MULTILINE)
    }
    if "free" not in pages or "inactive" not in pages:
        raise ValueError("Missing vm_stat page counts")
    return int(match[1]) * (pages["free"] + pages["inactive"] + pages.get("speculative", 0))


def parse_memory_pressure(text: str) -> float | None:
    """Read the optional macOS memory_pressure -Q free percentage."""
    import re

    match = re.search(r"System-wide memory free percentage:\s*(\d+(?:\.\d+)?)%", text)
    if match and 0 <= (percent := float(match[1])) <= 100:
        return percent
    return None


def _mac_command(*args: str, timeout: float = 0.1) -> str:
    import subprocess

    try:
        return subprocess.check_output(
            args,
            env={"LC_ALL": "C"},
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
        )
    except subprocess.SubprocessError as exc:
        raise OSError("macOS memory query failed") from exc


class MacOSMemoryBackend:
    _total: int | None = None

    def snapshot(self) -> MemorySnapshot:
        return self._sample(diagnostics=True)

    def fast_snapshot(self) -> MemorySnapshot:
        """Bound the hook path and skip the optional pressure query."""
        return self._sample(diagnostics=False)

    def _sample(self, diagnostics: bool) -> MemorySnapshot:
        timeout = 0.1 if diagnostics else 0.015
        if self._total is None:
            self._total = int(_mac_command("/usr/sbin/sysctl", "-n", "hw.memsize", timeout=timeout))
        total = self._total / _GIB
        counters = _mac_command("/usr/bin/vm_stat", timeout=timeout)
        available = min(total, parse_vm_stat(counters) / _GIB)
        # The pressure index differs from the fraction of unoccupied pages.
        # Keep it as a diagnostic only. -Q queries without simulating pressure.
        percent = None
        if diagnostics:
            try:
                percent = parse_memory_pressure(_mac_command("/usr/bin/memory_pressure", "-Q"))
            except OSError:
                pass
        return MemorySnapshot(
            total,
            available,
            physical_total_gb=total,
            physical_available_gb=available,
            platform="macos",
            memory_free_percent=percent,
        )


def get_backend() -> MemoryBackend:
    """Choose a native probe. Unsupported hosts fail closed."""
    if sys.platform == "win32":
        return WindowsMemoryBackend()
    if sys.platform.startswith("linux"):
        return LinuxMemoryBackend()
    if sys.platform == "darwin":
        return MacOSMemoryBackend()
    raise OSError("Unsupported operating system")
