"""Kamer96 | v0.1.0 | Standard-library configuration, state records and reports.

Import via agent_ram_gate. GateConfig.load reads optional JSON and environment
overrides. No writes. All sizes ending in _gb use GiB and timestamps use Unix time.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .memory import MemorySnapshot


def number(value: float, name: str, *, zero: bool = False) -> float:
    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or value < 0
        or (not zero and value == 0)
    ):
        qualifier = "nonnegative" if zero else "positive"
        raise ValueError(f"{name} must be a finite {qualifier} number")
    return value


def validate_label(value: str) -> str:
    if not isinstance(value, str) or not value.isprintable() or not 1 <= len(value) <= 128:
        raise ValueError("use a printable label or profile of 1 to 128 characters")
    return value


@dataclass(frozen=True)
class Profile:
    est_gb: float
    rampup_sec: float
    max_lease_sec: float

    def __post_init__(self):
        number(self.est_gb, "est_gb")
        number(self.rampup_sec, "rampup_sec", zero=True)
        number(self.max_lease_sec, "max_lease_sec")


DEFAULT_PROFILES = {
    "light_subagent": Profile(0.5, 15, 600),
    "browser_agent": Profile(1.2, 25, 900),
    "cli_agent": Profile(2.2, 30, 1200),
    "heavy_cmd": Profile(1.6, 20, 1800),
}


def state_directory() -> Path:
    return Path(os.getenv("AGENT_RAM_GATE_DIR") or "~/.agent-ram-gate").expanduser()


@dataclass(frozen=True)
class GateConfig:
    state_dir: Path = field(default_factory=state_directory)
    max_used_gb: float | None = None
    profiles: dict[str, Profile] = field(default_factory=lambda: DEFAULT_PROFILES.copy())
    max_wait_boost_sec: float = 30.0
    poll_interval_sec: float = 0.1
    lock_timeout_sec: float = 5.0
    heartbeat_sec: float = 10.0

    def __post_init__(self):
        object.__setattr__(self, "state_dir", Path(self.state_dir).expanduser().absolute())
        if self.max_used_gb is not None:
            number(self.max_used_gb, "max_used_gb")
        number(self.max_wait_boost_sec, "max_wait_boost_sec", zero=True)
        for key in ("poll_interval_sec", "lock_timeout_sec", "heartbeat_sec"):
            number(getattr(self, key), key)
        object.__setattr__(self, "profiles", {**DEFAULT_PROFILES, **self.profiles})
        for name, profile in self.profiles.items():
            validate_label(name)
            if not isinstance(profile, Profile):
                raise ValueError("profiles must contain Profile instances")

    @classmethod
    def load(cls, *, max_used_gb: float | None = None) -> GateConfig:
        directory = state_directory()
        try:
            settings = json.loads((directory / "config.json").read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            settings = {}
        except (json.JSONDecodeError, UnicodeError) as exc:
            raise ValueError("config.json must contain valid UTF-8 JSON") from exc
        if not isinstance(settings, dict):
            raise ValueError("config.json must be a JSON object")
        if "state_dir" in settings:
            raise ValueError("config.json.state_dir is not supported; set AGENT_RAM_GATE_DIR")
        allowed = {
            "max_used_gb",
            "max_wait_boost_sec",
            "poll_interval_sec",
            "lock_timeout_sec",
            "heartbeat_sec",
            "profiles",
        }
        if settings.keys() - allowed:
            raise ValueError("config.json contains an unknown setting")
        profiles = DEFAULT_PROFILES.copy()
        custom = settings.pop("profiles", {})
        if not isinstance(custom, dict):
            raise ValueError("config.json.profiles must be a JSON object")
        fields = {"est_gb", "rampup_sec", "max_lease_sec"}
        for key, values in custom.items():
            validate_label(key)
            if not isinstance(values, dict):
                raise ValueError("config.json.profiles entries must be JSON objects")
            if values.keys() - fields:
                raise ValueError("config.json.profiles contains an unknown profile field")
            if key not in profiles and fields - values.keys():
                raise ValueError("custom profiles require est_gb, rampup_sec and max_lease_sec")
            for field_name, value in values.items():
                number(value, f"config.json.profiles.{field_name}", zero=field_name == "rampup_sec")
            profiles[key] = (
                replace(profiles[key], **values) if key in profiles else Profile(**values)
            )
        for key, value in settings.items():
            if key == "max_used_gb" and value is None:
                continue
            number(value, f"config.json.{key}", zero=key == "max_wait_boost_sec")
        if max_used_gb is not None:
            settings["max_used_gb"] = max_used_gb
        elif "AGENT_RAM_GATE_CAP_GB" in os.environ:
            settings["max_used_gb"] = float(os.environ["AGENT_RAM_GATE_CAP_GB"])
        return cls(state_dir=directory, profiles=profiles, **settings)

    def cap(self, total_gb: float) -> float:
        if self.max_used_gb is not None:
            return self.max_used_gb
        return max(2.0, min(round(total_gb * 0.85, 2), total_gb - 2.0))


@dataclass(frozen=True)
class Slot:
    id: str
    pid: int
    label: str
    profile: str
    est_gb: float
    acquired_at: float
    rampup_until: float
    heartbeat_at: float
    expires_at: float
    max_lease_sec: float
    wait_sec: float


@dataclass(frozen=True)
class WaitEntry:
    id: str
    pid: int
    label: str
    profile: str
    est_gb: float
    queued_at: float
    expires_at: float


@dataclass(frozen=True)
class AdmissionDecision:
    admitted: bool
    reason: str
    retry_after_sec: float
    est_gb: float
    effective_used_gb: float
    reserved_gb: float
    cap_gb: float
    queue_length: int


@dataclass(frozen=True)
class ExplainReport:
    memory: MemorySnapshot
    used_gb: float
    reserved_gb: float
    effective_used_gb: float
    cap_gb: float
    slots: list[Slot]
    queue: list[WaitEntry]
    reservations: list[Slot]
    next_expiry_sec: float | None
    decision: AdmissionDecision
    as_of: float


@dataclass(frozen=True)
class BenchmarkResult:
    name: str
    workers: int
    alloc_mb: int
    hold_sec: float
    cap_offset_mb: int
    peak_mb: int
    breaches: int
    completed: int
    p50_wait_sec: float
    p95_wait_sec: float
    throughput: float
    elapsed_sec: float
