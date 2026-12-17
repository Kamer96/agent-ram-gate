"""Kamer96 | pytest tests/test_hooks.py | Unit tests for hook snippet generation."""

import pytest

from agent_ram_gate.hooks import hook_example


@pytest.mark.parametrize("client", ["claude-code", "codex", "cursor", "windsurf"])
def test_default_hook_preserves_bash_matcher(client):
    data = hook_example(client)
    assert list(data["hooks"]) == ["PreToolUse"]
    group = data["hooks"]["PreToolUse"][0]
    assert group["matcher"] == "Bash"
    assert group["hooks"] == [
        {
            "type": "command",
            "command": "agent-ram-gate check --profile cli_agent --quiet",
            "timeout": 2,
        }
    ]


def test_claude_code_subagents_hook():
    data = hook_example("claude-code", profile="light_subagent", subagents=True)
    assert set(data["hooks"]) == {"PreToolUse", "SubagentStart"}
    pre = data["hooks"]["PreToolUse"][0]
    sub = data["hooks"]["SubagentStart"][0]
    assert pre["matcher"] == "Agent|Task|Bash"
    assert sub["matcher"] == ".*"
    expected = {
        "type": "command",
        "command": "agent-ram-gate check --profile light_subagent --quiet",
        "timeout": 2,
    }
    assert pre["hooks"] == [expected]
    assert sub["hooks"] == [expected]
    # Handlers must not alias the same mutable dict.
    assert pre["hooks"][0] is not sub["hooks"][0]


@pytest.mark.parametrize("client", ["codex", "cursor", "windsurf"])
def test_non_claude_clients_reject_subagents(client):
    with pytest.raises(ValueError, match="claude-code"):
        hook_example(client, subagents=True)


@pytest.mark.parametrize(
    ("client", "program"),
    [("claude-code", "claude"), ("codex", "codex"), ("cursor", "cursor"), ("windsurf", "windsurf")],
)
def test_wrapper_uses_queued_run_contract(client, program):
    assert (
        hook_example(client, profile="heavy_cmd", wrapper=True)
        == f"agent-ram-gate run --profile heavy_cmd --timeout 300 -- {program}"
    )


@pytest.mark.parametrize("client", ["claude-code", "codex", "cursor", "windsurf"])
def test_all_tools_sets_wildcard_matcher(client):
    data = hook_example(client, all_tools=True)
    assert list(data["hooks"]) == ["PreToolUse"]
    assert data["hooks"]["PreToolUse"][0]["matcher"] == ".*"


def test_subagents_combined_with_custom_matcher_or_all_tools():
    custom = hook_example("claude-code", matcher="Bash|Task", subagents=True)
    assert custom["hooks"]["PreToolUse"][0]["matcher"] == "Bash|Task"
    assert custom["hooks"]["SubagentStart"][0]["matcher"] == ".*"

    wildcard = hook_example("claude-code", all_tools=True, subagents=True)
    assert wildcard["hooks"]["PreToolUse"][0]["matcher"] == ".*"
    assert wildcard["hooks"]["SubagentStart"][0]["matcher"] == ".*"


@pytest.mark.parametrize(
    "matcher",
    [
        "Bash",
        "Bash|Agent|Task",
        "Agent|Task|Bash",
        ".*",
        "mcp__server.*|Bash-1_test",
        "a" * 128,
    ],
)
def test_valid_matchers_accepted(matcher):
    data = hook_example("claude-code", matcher=matcher)
    assert data["hooks"]["PreToolUse"][0]["matcher"] == matcher


@pytest.mark.parametrize(
    "bad_matcher",
    [
        "",
        "|Bash",
        "Bash|",
        "Bash||Task",
        "Bash Task",
        "Bash;id",
        "Bash&&id",
        "Bash\n",
        "Bash$(id)",
        "Bash/Task",
        "a" * 129,
        123,
    ],
)
def test_invalid_matchers_rejected(bad_matcher):
    with pytest.raises(ValueError, match="matcher"):
        hook_example("claude-code", matcher=bad_matcher)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"wrapper": True, "matcher": "Bash"},
        {"wrapper": True, "subagents": True},
        {"wrapper": True, "all_tools": True},
        {"all_tools": True, "matcher": "Bash"},
    ],
)
def test_conflicting_hook_options_rejected(kwargs):
    with pytest.raises(ValueError):
        hook_example("claude-code", **kwargs)


def test_unknown_client_and_unsafe_profile_rejected():
    with pytest.raises(ValueError, match="client"):
        hook_example("other-cli")
    with pytest.raises(ValueError, match="profile"):
        hook_example("claude-code", profile="bad;cmd")
