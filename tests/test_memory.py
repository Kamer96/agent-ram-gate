"""Kamer96 v0.1.0. Run pytest tests/test_memory.py for fixtures and a live read."""

import ctypes
import subprocess
from unittest.mock import Mock, patch

import pytest

from agent_ram_gate import memory

GIB = 1 << 30
MEMINFO = """MemTotal:       16777216 kB
MemFree:          524288 kB
MemAvailable:    8388608 kB
Cached:          7000000 kB
HugePages_Total:       0
"""
VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                   32768.
Pages active:                 20000.
Pages inactive:               16384.
Pages speculative:            16384.
Pages purgeable:               3000.
"""


def test_live_host_snapshot():
    sample = memory.get_backend().snapshot()
    assert 0 < sample.total_gb <= sample.physical_total_gb
    assert 0 <= sample.available_gb <= sample.total_gb
    assert sample.used_gb + sample.available_gb == pytest.approx(sample.total_gb)


def test_mock_counters_are_mutable():
    backend = memory.MockMemoryBackend(total_gb=8, available_gb=2)
    sample = backend.snapshot()
    backend.available_gb = 5
    assert sample.used_gb == 6 and backend.snapshot().used_gb == 3


@pytest.mark.parametrize(
    "total, available", [(0, 0), (1, -1), (2, 7), (float("inf"), 0), (1, float("nan"))]
)
def test_fail_closed_on_invalid_counters(total, available):
    with pytest.raises(ValueError):
        memory.MemorySnapshot(total, available)


def test_windows_physical_and_commit(monkeypatch):
    def populate(pointer):
        record = pointer._obj
        assert record.dwLength == 64
        record.ullTotalPhys = 32 * GIB
        record.ullAvailPhys = 12 * GIB
        record.ullTotalPageFile = 48 * GIB
        record.ullAvailPageFile = 3 * GIB
        return 1

    kernel = Mock()
    kernel.GlobalMemoryStatusEx.side_effect = populate
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=kernel), raising=False)
    sample = memory.WindowsMemoryBackend().snapshot()
    assert sample.total_gb == 32 and sample.available_gb == 12
    assert sample.commit_limit_gb == 48 and sample.commit_used_gb == 45


def test_windows_os_error_is_not_treated_as_free_memory(monkeypatch):
    kernel = Mock()
    kernel.GlobalMemoryStatusEx.return_value = 0
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=kernel), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(ctypes, "WinError", OSError, raising=False)
    with pytest.raises(OSError):
        memory.WindowsMemoryBackend().snapshot()


def test_meminfo_prefers_available_and_handles_legacy_kernel():
    assert memory.parse_meminfo(MEMINFO) == (16 * GIB, 8 * GIB)
    legacy = MEMINFO.replace("MemAvailable", "Ignored")
    assert memory.parse_meminfo(legacy) == (16 * GIB, GIB // 2)
    with pytest.raises(ValueError):
        memory.parse_meminfo("MemTotal: 1024 kB")


@pytest.fixture
def linux(tmp_path, monkeypatch):
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    backend = memory.LinuxMemoryBackend(
        tmp_path / "proc", tmp_path / "cgroup", tmp_path / ".dockerenv"
    )
    (backend.proc / "sys/kernel").mkdir(parents=True)
    (backend.proc / "self").mkdir()
    (backend.proc / "meminfo").write_text(MEMINFO)
    backend.cgroup.mkdir()
    return backend


def test_linux_unlimited_and_detection(linux):
    (linux.cgroup / "memory.max").write_text("max\n")
    sample = linux.snapshot()
    assert sample.total_gb == 16 and sample.available_gb == 8
    assert sample.cgroup_limit_gb is None
    assert not sample.is_wsl and not sample.is_docker
    (linux.proc / "sys/kernel/osrelease").write_text("5.15.0-microsoft-standard-WSL2")
    linux.docker_marker.touch()
    sample = linux.snapshot()
    assert sample.is_wsl and sample.is_docker


def test_cgroup_cannot_exceed_physical_headroom(linux):
    (linux.cgroup / "memory.max").write_text(str(24 * GIB))
    (linux.cgroup / "memory.current").write_text(str(GIB))
    sample = linux.snapshot()
    assert sample.cgroup_limit_gb == 24 and sample.total_gb == 16
    assert sample.available_gb == 8


def test_linux_nested_cgroup_parent_has_tighter_margin(linux):
    (linux.proc / "self/cgroup").write_text("2:cpu:/\n0::/docker/worker\n")
    leaf = linux.cgroup / "docker/worker"
    leaf.mkdir(parents=True)
    for path, limit, current in [(linux.cgroup, 12, 11), (leaf, 4, 2)]:
        (path / "memory.max").write_text(str(limit * GIB))
        (path / "memory.current").write_text(str(current * GIB))
    sample = linux.snapshot()
    assert sample.is_docker
    assert sample.physical_total_gb == 16 and sample.physical_available_gb == 8
    assert sample.total_gb == sample.cgroup_limit_gb == 4
    assert sample.cgroup_current_gb == 2
    assert sample.available_gb == 1


def test_cgroup_over_budget_and_namespace_escape(linux):
    (linux.proc / "self/cgroup").write_text("0::/../other")
    (linux.cgroup.parent / "memory.max").write_text("invalid")
    (linux.cgroup / "memory.max").write_text(str(2 * GIB))
    (linux.cgroup / "memory.current").write_text(str(3 * GIB))
    sample = linux.snapshot()
    assert sample.available_gb == 0 and sample.used_gb == 2


def test_cgroup_missing_current_fails_closed(linux):
    (linux.cgroup / "memory.max").write_text(str(GIB))
    with pytest.raises(OSError):
        linux.snapshot()


def test_macos_16k_pages_with_variable_spacing():
    stats = """Mach Virtual Memory Statistics: (page size of  16384  bytes)
    Pages free:\t65536.
    Pages active:     8192.
    Pages inactive:   24576.
    Pages speculative:\t8192.
    """
    assert memory.parse_vm_stat(stats) == GIB + GIB // 2


def test_macos_page_sizes_and_invalid_output():
    assert memory.parse_vm_stat(VM_STAT) == GIB
    assert memory.parse_vm_stat(VM_STAT.replace("16384 bytes", "4096 bytes")) == GIB // 4
    with pytest.raises(ValueError):
        memory.parse_vm_stat("Pages free: 123.")
    assert memory.parse_memory_pressure("unavailable") is None


def test_macos_query_only_pressure_and_cached_total():
    backend = memory.MacOSMemoryBackend()
    pressure = "System-wide memory free percentage: 24%"
    outputs = [str(8 * GIB), VM_STAT, pressure, VM_STAT]
    with patch("subprocess.check_output", side_effect=outputs) as command:
        sample = backend.snapshot()
        fast = backend.fast_snapshot()
    assert command.call_count == 4
    assert command.call_args_list[2].args[0] == ("/usr/bin/memory_pressure", "-Q")
    assert command.call_args.kwargs["timeout"] <= 0.02
    assert sample.total_gb == 8
    assert sample.available_gb == fast.available_gb == 1
    assert sample.memory_free_percent == 24 and fast.memory_free_percent is None


def test_macos_pressure_query_optional_and_vm_stat_required():
    backend = memory.MacOSMemoryBackend()
    timeout = subprocess.TimeoutExpired("probe", 0.1)
    outputs = [str(8 * GIB), VM_STAT, timeout, timeout]
    with patch("subprocess.check_output", side_effect=outputs):
        assert backend.snapshot().memory_free_percent is None
        with pytest.raises(OSError):
            backend.fast_snapshot()
