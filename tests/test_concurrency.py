"""Exercise the file-backed scheduler with independent callers.

Run with pytest tests/test_concurrency.py. Uses only a temporary state directory
and a fixed memory snapshot. No host memory is reserved by these tests.
"""

import multiprocessing
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from functools import partial
from pathlib import Path

import pytest

from agent_ram_gate import GateConfig, Profile, RamGate
from agent_ram_gate.memory import MockMemoryBackend


def _engine(directory: Path) -> RamGate:
    # 2 GiB already used, leaving space for exactly two ramp-up reservations.
    config = GateConfig(
        state_dir=directory,
        max_used_gb=4,
        profiles={"test": Profile(est_gb=1, rampup_sec=60, max_lease_sec=120)},
        poll_interval_sec=0.015,
    )
    return RamGate(config, backend=MockMemoryBackend(total_gb=8, available_gb=6))


# Spawned workers can inherit synchronization primitives only at pool startup.
_sync = threading.local()


def _attach_barriers(start, pair) -> None:
    _sync.start = start
    _sync.pair = pair


def _contend(directory: Path) -> tuple[int, int]:
    engine = _engine(directory)
    _sync.start.wait(timeout=20)
    with engine.gate("test", timeout=15):
        begin = time.monotonic_ns()
        # A scheduler that serializes all callers must also fail this test.
        _sync.pair.wait(timeout=10)
        time.sleep(0.05)
        return begin, time.monotonic_ns()


@pytest.mark.parametrize("kind, workers", [("threads", 12), ("processes", 6)])
def test_stampede_never_exceeds_capacity(tmp_path, kind, workers):
    if kind == "processes":
        context = multiprocessing.get_context("spawn")
        executor = partial(ProcessPoolExecutor, mp_context=context)
        barrier = context.Barrier
    else:
        executor = ThreadPoolExecutor
        barrier = threading.Barrier

    with executor(
        max_workers=workers,
        initializer=_attach_barriers,
        initargs=(barrier(workers), barrier(2)),
    ) as pool:
        intervals = list(pool.map(_contend, [tmp_path] * workers, timeout=45))

    # Reconstruct real overlaps independently of the gate's own state. When
    # timestamps tie, end events precede starts for half-open intervals.
    events = [(start, 1) for start, _ in intervals] + [(end, -1) for _, end in intervals]
    active = peak = 0
    for _, delta in sorted(events):
        active += delta
        peak = max(peak, active)
    assert peak == 2, intervals
    report = _engine(tmp_path).explain()
    assert not report.slots and not report.queue


def test_timeout_leaves_no_waiter_or_extra_reservation(tmp_path):
    holder, contender = _engine(tmp_path), _engine(tmp_path)
    with holder.gate("test", timeout=2), holder.gate("test", timeout=2):
        with pytest.raises(TimeoutError):
            contender.acquire("test", timeout=0.1)
        report = holder.explain()
        assert len(report.slots) == 2
        assert not report.queue
    with contender.gate("test", timeout=2):
        assert len(holder.explain().slots) == 1


def test_check_reads_complete_snapshots_during_atomic_replacements(tmp_path):
    writer = _engine(tmp_path)
    start = threading.Barrier(5, timeout=10)
    stop = threading.Event()

    def read_snapshots():
        reader = _engine(tmp_path)
        start.wait()
        while True:
            decision = reader.check("test")
            # One slot stays live throughout. A missing or partially written
            # file must never look like an empty gate to a concurrent reader.
            assert decision.reserved_gb in (1, 2)
            assert decision.admitted == (decision.reserved_gb == 1)
            if stop.wait(0.002):
                return

    with writer.gate("test", timeout=2), ThreadPoolExecutor(max_workers=4) as pool:
        readers = [pool.submit(read_snapshots) for _ in range(4)]
        try:
            start.wait()
            for _ in range(24):
                with writer.gate("test", timeout=2):
                    pass
        finally:
            stop.set()
        for result in readers:
            result.result()


def _abandon_capacity(directory: Path) -> None:
    engine = _engine(directory)
    engine.acquire("test", timeout=2)
    engine.acquire("test", timeout=2)
    # Deliberately exit without releasing either slot.


def test_process_exit_recovers_capacity_before_lease_expiry(tmp_path):
    observer = _engine(tmp_path)
    with ProcessPoolExecutor(
        max_workers=1, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        pool.submit(_abandon_capacity, tmp_path).result(timeout=20)
        assert len(observer.explain().slots) == 2

    with observer.gate("test", timeout=2):
        assert len(observer.explain().slots) == 1
    report = observer.explain()
    assert not report.slots and not report.queue
