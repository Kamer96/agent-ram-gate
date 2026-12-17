"""Kamer96 | v0.1.0 | Cooperative single-host admission control.

Use RamGate.check for a read-only hint or RamGate.gate for a renewable slot.
Mutations take a FileLock and atomically replace state.json. The lock is never
held while waiting for capacity or running user code. No hard memory enforcement.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .lock import FileLock, pid_alive
from .memory import MemoryBackend, MemorySnapshot, get_backend
from .models import (
    AdmissionDecision,
    ExplainReport,
    GateConfig,
    Profile,
    Slot,
    WaitEntry,
    number,
    validate_label,
)


@dataclass
class _State:
    slots: list[Slot]
    queue: list[WaitEntry]

    @classmethod
    def read(cls, path: Path) -> _State:
        for attempt in range(25):
            try:
                raw = path.read_bytes()
                break
            except FileNotFoundError:
                return cls([], [])
            except PermissionError:
                # Windows can briefly deny opens across an atomic replacement.
                if os.name != "nt" or attempt == 24:
                    raise
                time.sleep(min(0.05, 0.004 * (attempt + 1)))
        try:
            data = json.loads(raw)
            if data["version"] != 1 or not all(
                isinstance(data[k], list) for k in ("slots", "queue")
            ):
                raise ValueError
            state = cls([Slot(**s) for s in data["slots"]], [WaitEntry(**w) for w in data["queue"]])
            seen = set()
            for item in (*state.slots, *state.queue):
                validate_label(item.id)
                validate_label(item.profile)
                validate_label(item.label)
                if item.id in seen or type(item.pid) is not int or not 0 < item.pid <= 0x7FFFFFFF:
                    raise ValueError
                seen.add(item.id)
                number(item.est_gb, "est_gb")
                number(item.expires_at, "expires_at")
                if isinstance(item, Slot):
                    number(item.acquired_at, "acquired_at")
                    number(item.rampup_until, "rampup_until")
                    number(item.max_lease_sec, "max_lease_sec")
                    number(item.heartbeat_at, "heartbeat_at")
                    number(item.wait_sec, "wait_sec", zero=True)
                else:
                    number(item.queued_at, "queued_at")
            return state
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            raise ValueError("invalid state.json, stop workers and inspect the state file") from exc

    def save(self, path: Path) -> None:
        temp = path.with_name(f".state-{os.urandom(8).hex()}.tmp")
        try:
            fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                json.dump({"version": 1, **asdict(self)}, stream, allow_nan=False)
            # Windows readers/AV may briefly deny delete sharing during a lock-free check.
            for attempt in range(25):
                try:
                    os.replace(temp, path)
                    break
                except PermissionError:
                    if os.name != "nt" or attempt == 24:
                        raise
                    time.sleep(min(0.05, 0.004 * (attempt + 1)))
        finally:
            temp.unlink(missing_ok=True)

    def reap(self, now: float, remove: str | None = None) -> int:
        alive = {}

        def keep(item):
            if item.id == remove or item.expires_at <= now:
                return False
            if item.pid not in alive:
                alive[item.pid] = pid_alive(item.pid)
            return alive[item.pid]

        before = len(self.slots) + len(self.queue)
        self.slots = list(filter(keep, self.slots))
        self.queue = list(filter(keep, self.queue))
        return before - len(self.slots) - len(self.queue)


class RamGate:
    def __init__(self, config: GateConfig | None = None, backend: MemoryBackend | None = None):
        self.config = config if config is not None else GateConfig.load()
        self.backend = backend if backend is not None else get_backend()
        self._path = self.config.state_dir / "state.json"

    def _lock(self, remaining: float | None = None) -> FileLock:
        timeout = self.config.lock_timeout_sec
        if remaining is not None:
            timeout = min(timeout, max(0.0, remaining))
        return FileLock(self._path.with_suffix(".lock"), timeout=timeout)

    def _profile(self, name: str, est_gb: float | None) -> Profile:
        if name not in self.config.profiles:
            raise ValueError(f"unknown profile: {name!r}")
        profile = self.config.profiles[name]
        return profile if est_gb is None else replace(profile, est_gb=est_gb)

    def _report(
        self,
        state: _State,
        memory: MemorySnapshot,
        now: float,
        estimate: float,
        request_id: str | None = None,
    ) -> ExplainReport:
        pending = [s for s in state.slots if s.rampup_until > now]
        reserved = sum((s.est_gb for s in pending), 0.0)
        effective = memory.used_gb + reserved
        cap = self.config.cap(memory.total_gb)
        limits = {
            "memory cap": cap - effective,
            "available memory": memory.available_gb - reserved,
        }
        if memory.commit_limit_gb is not None and memory.commit_used_gb is not None:
            limits["commit budget"] = memory.commit_limit_gb - memory.commit_used_gb - reserved
        limiting = min(limits, key=limits.get)
        spare = limits[limiting] + 1e-12
        events = [s.rampup_until for s in pending] + [s.expires_at for s in state.slots]
        next_expiry = min(events) - now if events else None
        admitted = estimate <= spare
        reason = "capacity available" if admitted else f"insufficient {limiting}"
        # Only the first fitting request can enter. An aged non-fitting
        # request closes the backfill window until it can run or leaves.
        for entry in state.queue:
            if entry.id == request_id:
                break
            if entry.est_gb <= spare:
                admitted, reason = False, f"FIFO priority for PID {entry.pid} ({entry.label})"
                break
            if now - entry.queued_at >= self.config.max_wait_boost_sec:
                admitted, reason = False, f"protected waiter PID {entry.pid} ({entry.label})"
                break
        retry = 0.0 if admitted else max(0.1, min(5.0, next_expiry or 1.0))
        decision = AdmissionDecision(
            admitted, reason, retry, estimate, effective, reserved, cap, len(state.queue)
        )
        return ExplainReport(
            memory,
            memory.used_gb,
            reserved,
            effective,
            cap,
            state.slots,
            state.queue,
            pending,
            next_expiry,
            decision,
            now,
        )

    def _inspect(self, profile: str, est_gb: float | None, *, fast: bool) -> ExplainReport:
        spec = self._profile(profile, est_gb)
        sample = self.backend.snapshot
        if fast:
            sample = getattr(self.backend, "fast_snapshot", sample)
        memory = sample()
        state = _State.read(self._path)
        now = time.time()
        state.reap(now)
        return self._report(state, memory, now, spec.est_gb)

    def check(
        self, profile: str = "cli_agent", *, est_gb: float | None = None
    ) -> AdmissionDecision:
        """One advisory snapshot. Does not lock, enqueue or reserve."""
        return self._inspect(profile, est_gb, fast=True).decision

    def explain(self, profile: str = "cli_agent", *, est_gb: float | None = None) -> ExplainReport:
        return self._inspect(profile, est_gb, fast=False)

    def acquire(
        self,
        profile: str = "cli_agent",
        *,
        est_gb: float | None = None,
        label: str | None = None,
        timeout: float | None = 300,
        pid: int | None = None,
    ) -> Slot:
        """Wait for an atomic reservation. A timeout of zero makes one attempt."""
        spec = self._profile(profile, est_gb)
        owner = os.getpid() if pid is None else pid
        if not pid_alive(owner):
            raise ValueError("owner PID must be alive")
        if timeout is not None:
            number(timeout, "timeout", zero=True)
        label = validate_label(profile if label is None else label)
        uid = os.urandom(16).hex()
        start = time.monotonic()
        deadline = start + timeout if timeout is not None else None
        queued = False
        reason = "capacity unavailable"
        try:
            while True:
                left = None if deadline is None else deadline - time.monotonic()
                if queued and left is not None and left <= 0:
                    raise TimeoutError(reason)
                with self._lock(left):
                    state = _State.read(self._path)
                    memory = self.backend.snapshot()
                    now = time.time()
                    dirty = bool(state.reap(now))
                    if timeout != 0 and deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError(reason)
                    if spec.est_gb > min(memory.total_gb, self.config.cap(memory.total_gb)) + 1e-12:
                        raise TimeoutError("estimate exceeds total memory or configured cap")
                    decision = self._report(state, memory, now, spec.est_gb, uid).decision
                    if decision.admitted:
                        if owner != os.getpid() and not pid_alive(owner):
                            raise ValueError("owner PID exited while queued")
                        state.queue = [w for w in state.queue if w.id != uid]
                        slot = Slot(
                            uid,
                            owner,
                            label,
                            profile,
                            spec.est_gb,
                            now,
                            now + spec.rampup_sec,
                            now,
                            now + spec.max_lease_sec,
                            spec.max_lease_sec,
                            time.monotonic() - start,
                        )
                        state.slots.append(slot)
                        state.save(self._path)
                        queued = False
                        return slot
                    reason = decision.reason
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError(reason)
                    # Refresh a liveness lease occasionally, not every poll.
                    ttl = max(30.0, 4 * self.config.poll_interval_sec)
                    expiry = now + ttl
                    if deadline is not None:
                        expiry = min(expiry, now + deadline - time.monotonic())
                    for index, entry in enumerate(state.queue):
                        if entry.id == uid:
                            if expiry - entry.expires_at > ttl / 3:
                                state.queue[index] = replace(entry, expires_at=expiry)
                                dirty = True
                            break
                    else:
                        state.queue.append(
                            WaitEntry(uid, os.getpid(), label, profile, spec.est_gb, now, expiry)
                        )
                        dirty = True
                    queued = True
                    if dirty:
                        state.save(self._path)
                pause = self.config.poll_interval_sec
                if deadline is not None:
                    pause = min(pause, max(0.0, deadline - time.monotonic()))
                time.sleep(pause)
        finally:
            if queued:
                self._remove(uid)

    def _remove(self, uid: str | None) -> int:
        with self._lock():
            state = _State.read(self._path)
            removed = state.reap(time.time(), uid)
            if removed:
                state.save(self._path)
            return removed

    def prune(self) -> int:
        """Remove expired or dead owners and return the number of records removed."""
        return self._remove(None)

    def release(self, slot: Slot | str) -> bool:
        uid = slot.id if isinstance(slot, Slot) else slot
        with self._lock():
            state = _State.read(self._path)
            found = any(s.id == uid for s in state.slots)
            if found:
                state.slots = [s for s in state.slots if s.id != uid]
                state.save(self._path)
            return found

    def heartbeat(self, slot: Slot | str) -> bool:
        """Extend an active lease without resetting the ramp-up window."""
        uid = slot.id if isinstance(slot, Slot) else slot
        with self._lock():
            state = _State.read(self._path)
            now = time.time()
            for index, item in enumerate(state.slots):
                if item.id == uid and item.expires_at > now and pid_alive(item.pid):
                    state.slots[index] = replace(
                        item, heartbeat_at=now, expires_at=now + item.max_lease_sec
                    )
                    state.save(self._path)
                    return True
            return False

    @contextmanager
    def gate(self, profile: str = "cli_agent", **kwargs):
        """Hold a slot, renewing until context exit, including exception paths."""
        from threading import Event, Thread

        stop = Event()
        slot = self.acquire(profile, **kwargs)
        interval = min(self.config.heartbeat_sec, slot.max_lease_sec / 3)

        def renew():
            while not stop.wait(interval):
                try:
                    if not self.heartbeat(slot):
                        break
                except TimeoutError:
                    continue

        thread = Thread(target=renew, name="ram-gate-heartbeat", daemon=True)
        try:
            thread.start()
            yield slot
        finally:
            stop.set()
            if thread.ident is not None:
                thread.join()
            self.release(slot)


def acquire(profile="cli_agent", *, config=None, backend=None, **kwargs) -> Slot:
    return RamGate(config, backend).acquire(profile, **kwargs)


def release(slot: Slot | str, *, config=None, backend=None) -> bool:
    return RamGate(config, backend).release(slot)


def gate(profile="cli_agent", *, config=None, backend=None, **kwargs):
    return RamGate(config, backend).gate(profile, **kwargs)
