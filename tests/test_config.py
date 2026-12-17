"""Offline config.json validation and read-only loading contracts."""

import json

import pytest

from agent_ram_gate import GateConfig, Profile


@pytest.fixture
def config_path(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_RAM_GATE_DIR", str(tmp_path))
    monkeypatch.delenv("AGENT_RAM_GATE_CAP_GB", raising=False)
    return tmp_path / "config.json"


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ([], "JSON object"),
        ({"state_dir": "."}, "AGENT_RAM_GATE_DIR"),
        ({"unknown": 1}, "unknown setting"),
        ({"profiles": []}, "profiles must be a JSON object"),
        ({"profiles": {"cli_agent": []}}, "entries must be JSON objects"),
        ({"profiles": {"custom": {"est_gb": 1}}}, "custom profiles require"),
        ({"profiles": {"cli_agent": {"extra": 1}}}, "unknown profile field"),
        ({"profiles": {"cli_agent": {"est_gb": 0}}}, "profiles.est_gb"),
        ({"profiles": {"cli_agent": {"rampup_sec": -1}}}, "profiles.rampup_sec"),
        ({"profiles": {"cli_agent": {"max_lease_sec": True}}}, "profiles.max_lease_sec"),
        ({"poll_interval_sec": 0}, "poll_interval_sec"),
        ({"max_used_gb": -1}, "max_used_gb"),
        ({"heartbeat_sec": float("inf")}, "heartbeat_sec"),
        ({"lock_timeout_sec": "1"}, "lock_timeout_sec"),
        ({"max_wait_boost_sec": -1}, "max_wait_boost_sec"),
    ],
)
def test_invalid_config_reports_field_without_writes(config_path, settings, message):
    config_path.write_text(json.dumps(settings), encoding="utf-8")
    original = config_path.read_bytes()
    with pytest.raises(ValueError, match=message):
        GateConfig.load()
    assert config_path.read_bytes() == original
    assert list(config_path.parent.iterdir()) == [config_path]


def test_invalid_json_reports_config_file(config_path):
    config_path.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="config.json must contain valid UTF-8 JSON"):
        GateConfig.load()


def test_valid_partial_and_custom_profiles(config_path, monkeypatch):
    config_path.write_text(
        json.dumps(
            {
                "max_used_gb": None,
                "max_wait_boost_sec": 0,
                "profiles": {
                    "cli_agent": {"rampup_sec": 0},
                    "custom": {"est_gb": 1, "rampup_sec": 0, "max_lease_sec": 30},
                },
            }
        ),
        encoding="utf-8",
    )
    config = GateConfig.load()
    assert config.max_used_gb is None
    assert config.max_wait_boost_sec == 0
    assert config.profiles["cli_agent"] == Profile(2.2, 0, 1200)
    assert config.profiles["custom"] == Profile(1, 0, 30)
    monkeypatch.setenv("AGENT_RAM_GATE_CAP_GB", "8")
    assert GateConfig.load().max_used_gb == 8
    assert GateConfig.load(max_used_gb=9).max_used_gb == 9
