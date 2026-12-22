"""Kamer96 | pytest tests/test_gate.py | Isolated scheduling and lock contracts."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent_ram_gate import (
    GateConfig,
    MemorySnapshot,
    Profile,
    RamGate,
    acquire,
    gate,
    release,
)
from agent_ram_gate.cli import main
from agent_ram_gate.lock import FileLock, pid_alive
from agent_ram_gate.memory import MockMemoryBackend
from agent_ram_gate.models import WaitEntry


@pytest.fixture
def engine(tmp_path):
    return RamGate(
        GateConfig(state_dir=tmp_path, max_used_gb=4, poll_interval_sec=0.01),
        MockMemoryBackend(total_gb=8, available_gb=6),
    )


def test_defaults_and_auto_cap():
    config = GateConfig()
    assert config.profiles == {
        "light_subagent": Profile(0.5, 15, 600),
        "browser_agent": Profile(1.2, 25, 900),
        "cli_agent": Profile(2.2, 30, 1200),
        "heavy_cmd": Profile(1.6, 20, 1800),
    }
    assert config.cap(32) == 27.2
    assert config.cap(8) == 6
    assert config.cap(3) == 2


def test_rampup_charges_before_os_counters_move(engine):
    with patch("time.time", return_value=1000) as clock:
        slot = engine.acquire("heavy_cmd", timeout=0)
        decision = engine.check("light_subagent")
        assert not decision.admitted and decision.retry_after_sec > 0
        assert decision.effective_used_gb == 3.6
        with pytest.raises(TimeoutError):
            engine.acquire("light_subagent", timeout=0)
        report = engine.explain()
        assert report.reservations == report.slots == [slot]
        assert report.next_expiry_sec == 20
        clock.return_value += 20
        assert engine.check("light_subagent").admitted
        assert not engine.explain().reservations
        assert engine.explain().slots == [slot]
        engine.backend.available_gb -= 1.6
        assert not engine.check("light_subagent").admitted
        assert engine.release(slot.id)
        assert not engine.release(slot)


def test_commit_and_physical_guard_even_with_large_cap(engine):
    engine.backend = SimpleNamespace(
        snapshot=lambda: MemorySnapshot(8, 6, commit_limit_gb=10, commit_used_gb=9.6)
    )
    assert "commit" in engine.check("light_subagent").reason
    high = RamGate(replace(engine.config, max_used_gb=100), MockMemoryBackend(8, 0.1))
    assert "available" in high.check("light_subagent").reason


def test_check_is_read_only_even_during_transaction(engine, tmp_path):
    assert engine.check("light_subagent").admitted
    assert not list(tmp_path.iterdir())
    with FileLock(tmp_path / "state.lock"):
        assert engine.check("light_subagent").admitted
        with pytest.raises(TimeoutError, match="lock"):
            engine.acquire("light_subagent", timeout=0)
    assert not (tmp_path / "state.json").exists()


@pytest.mark.parametrize("threshold", [12.5, 0])
def test_explain_backfill_countdown_is_read_only(engine, tmp_path, capsys, threshold):
    config = replace(engine.config, max_wait_boost_sec=threshold)
    queue = [
        asdict(WaitEntry("a", os.getpid(), "old", "cli_agent", 2.2, 970, 1010)),
        asdict(WaitEntry("b", os.getpid(), "new", "cli_agent", 2.2, 998, 1010)),
    ]
    path = tmp_path / "state.json"
    saved = json.dumps({"version": 1, "slots": [], "queue": queue}).encode()
    path.write_bytes(saved)

    with (
        patch.object(GateConfig, "load", return_value=config),
        patch("agent_ram_gate.gate.get_backend", return_value=engine.backend),
        patch("time.time", return_value=1000),
    ):
        assert main(["explain"]) == 0
        text = capsys.readouterr().out
        assert main(["explain", "--json"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert main(["status", "--json"]) == 0
        status = json.loads(capsys.readouterr().out)

    assert report["max_wait_boost_sec"] == threshold
    remaining = [entry["boost_remaining_sec"] for entry in report["queue"]]
    if threshold == 0:
        assert remaining == [0, 0]
        assert text.count("strict FIFO (0.00s)") == 2
    else:
        assert remaining == [0, 10.5]
        assert "waiting 30.00s  |  backfill protection active (0.00s)" in text
        assert "waiting 2.00s  |  backfill protection in 10.50s" in text
    assert "max_wait_boost_sec" not in status
    assert status["queue"] == queue
    assert path.read_bytes() == saved


def _wait_for_queue(engine, labels):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        if [item.label for item in engine.explain().queue] == labels:
            return
        time.sleep(0.005)
    pytest.fail("waiters did not reach expected queue order")


def test_fifo_respects_oldest_fitting_request(engine):
    first = engine.acquire(est_gb=2)
    order = []

    def contend(name):
        with engine.gate(est_gb=2, label=name, timeout=6):
            order.append(name)

    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(contend, "first")
        _wait_for_queue(engine, ["first"])
        b = pool.submit(contend, "second")
        _wait_for_queue(engine, ["first", "second"])
        engine.release(first)
        a.result()
        b.result()
    assert order == ["first", "second"]
    assert not engine.explain().queue


def test_backfill_closes_after_boost_and_reopens_after_head_leaves(engine):
    with patch("time.time", return_value=1000) as clock, ThreadPoolExecutor(1) as pool:
        # Keep the older request blocked by measured load, not a short ramp.
        engine.backend.available_gb = 5
        pending = pool.submit(engine.acquire, est_gb=2, label="large", timeout=None)
        try:
            _wait_for_queue(engine, ["large"])
            with engine.gate("light_subagent", timeout=1):
                assert [e.label for e in engine.explain().queue] == ["large"]
            clock.return_value += 29
            assert engine.check("light_subagent").admitted
            # The waiter renews its queue lease well before the boost threshold.
            deadline = time.monotonic() + 2
            while engine.explain().queue[0].expires_at <= 1030:
                assert time.monotonic() < deadline
                time.sleep(0.01)
            clock.return_value += 1
            decision = engine.check("light_subagent")
            assert not decision.admitted and "protected waiter" in decision.reason
            with pytest.raises(TimeoutError):
                engine.acquire("light_subagent", timeout=0.1)
        finally:
            engine.backend.available_gb = 6
        assert engine.release(pending.result(timeout=3))
        assert engine.check("light_subagent").admitted


def test_impossible_request_never_clogs_fifo(engine):
    with pytest.raises(TimeoutError, match="exceeds"):
        engine.acquire(est_gb=10, timeout=1)
    assert engine.check("light_subagent").admitted
    assert not engine.explain().queue


def test_slow_initial_probe_honors_positive_timeout(engine):
    sample = engine.backend.snapshot

    def slow():
        time.sleep(0.02)
        return sample()

    engine.backend.snapshot = slow
    with pytest.raises(TimeoutError):
        engine.acquire("light_subagent", timeout=0.005)
    assert not engine.explain().slots


def test_dead_pid_and_pruning(engine, tmp_path):
    slot = engine.acquire("heavy_cmd")
    path = tmp_path / "state.json"
    data = json.loads(path.read_bytes())
    data["slots"][0]["pid"] = 2147483647
    path.write_text(json.dumps(data), encoding="utf-8")
    assert not pid_alive(2147483647)
    assert engine.check("heavy_cmd").admitted
    assert engine.prune() == 1
    assert engine.prune() == 0
    assert not engine.release(slot)


def test_lease_renewal_never_extends_ramp(engine):
    with patch("time.time", return_value=1000) as clock:
        slot = engine.acquire("light_subagent")
        clock.return_value += 599
        assert engine.heartbeat(slot)
        refreshed = engine.explain().slots[0]
        assert refreshed.expires_at == slot.expires_at + 599
        assert refreshed.rampup_until == slot.rampup_until
        clock.return_value += 600
        assert not engine.heartbeat(slot.id)
        assert engine.prune() == 1


def test_context_heartbeat_and_exception_cleanup(engine):
    config = replace(engine.config, heartbeat_sec=0.02)
    with pytest.raises(RuntimeError, match="work failed"):
        with gate("light_subagent", config=config, backend=engine.backend) as slot:
            deadline = time.monotonic() + 3
            while engine.explain().slots[0].heartbeat_at == slot.heartbeat_at:
                assert time.monotonic() < deadline
                time.sleep(0.01)
            raise RuntimeError("work failed")
    assert not engine.explain().slots
    slot = acquire("browser_agent", config=config, backend=engine.backend)
    assert release(slot, config=config, backend=engine.backend)


def test_stale_lock_recovers_but_never_evicts_active_owner(tmp_path):
    path = tmp_path / "claim"
    path.write_text('{"pid":2147483647}', encoding="ascii")
    with FileLock(path, timeout=0):
        assert json.loads(path.read_bytes())["pid"] == os.getpid()
        with pytest.raises(TimeoutError):
            with FileLock(path, timeout=0.01, stale_sec=0):
                pytest.fail("live lock was stolen")
    assert not path.exists()
    path.write_text("partial", encoding="ascii")
    os.utime(path, (1, 1))
    with FileLock(path, timeout=0):
        assert path.is_file()


@pytest.mark.parametrize("bad", [0, -1, True, float("nan"), float("inf")])
def test_bad_estimates_fail_closed(engine, bad):
    with pytest.raises(ValueError):
        engine.check(est_gb=bad)


@pytest.mark.parametrize("payload", ["{", "{}", '{"version": 1, "slots": [{}], "queue": []}'])
def test_bad_state_is_preserved(engine, tmp_path, payload):
    path = tmp_path / "state.json"
    path.write_text(payload, encoding="utf-8")
    with pytest.raises(ValueError, match="invalid state"):
        engine.acquire("light_subagent")
    assert path.read_text(encoding="utf-8") == payload


def test_write_failure_does_not_destroy_existing_state(engine, tmp_path):
    engine.acquire("light_subagent")
    saved = (tmp_path / "state.json").read_bytes()
    with patch("os.replace", side_effect=OSError("disk unavailable")), pytest.raises(OSError):
        engine.acquire("light_subagent")
    assert (tmp_path / "state.json").read_bytes() == saved
    assert not list(tmp_path.glob("*.tmp"))
    assert not (tmp_path / "state.lock").exists()


def test_config_file_and_precedence(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_RAM_GATE_DIR", str(tmp_path))
    monkeypatch.delenv("AGENT_RAM_GATE_CAP_GB", raising=False)
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "max_used_gb": 7,
                "profiles": {
                    "cli_agent": {"est_gb": 1.3},
                    "custom": {"est_gb": 1.1, "rampup_sec": 12, "max_lease_sec": 100},
                },
            }
        ),
        encoding="utf-8",
    )
    config = GateConfig.load()
    assert config.max_used_gb == 7
    assert config.profiles["cli_agent"] == Profile(1.3, 30, 1200)
    assert config.profiles["custom"] == Profile(1.1, 12, 100)
    monkeypatch.setenv("AGENT_RAM_GATE_CAP_GB", "8")
    assert GateConfig.load().max_used_gb == 8
    assert GateConfig.load(max_used_gb=9).max_used_gb == 9
