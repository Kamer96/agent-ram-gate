"""Kamer96 | v0.1.2 | Print-only hook examples for four coding clients.

No settings files are changed. Do not interpolate a tool payload into a shell
command. The admission hint always uses a fixed, validated profile name.
"""

from __future__ import annotations

import re

_PROFILE_RE = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}")
_MATCHER_RE = re.compile(r"[a-zA-Z0-9_.*-]+(?:\|[a-zA-Z0-9_.*-]+)*")
_DEFAULT_MATCHER = "Bash"
_SUBAGENT_MATCHER = "Agent|Task|Bash"
_ALL_TOOLS_MATCHER = ".*"


def hook_example(
    client: str,
    profile: str = "cli_agent",
    *,
    wrapper: bool = False,
    matcher: str | None = None,
    subagents: bool = False,
    all_tools: bool = False,
):
    executables = {
        "claude-code": "claude",
        "codex": "codex",
        "cursor": "cursor",
        "windsurf": "windsurf",
    }
    if client not in executables:
        raise ValueError("unknown hook client")
    if not isinstance(profile, str) or not _PROFILE_RE.fullmatch(profile):
        raise ValueError("unsafe hook profile, use letters, digits, dot, underscore or hyphen")
    if wrapper:
        if matcher is not None or subagents or all_tools:
            raise ValueError(
                "--wrapper cannot be combined with --matcher, --subagents or --all-tools"
            )
        return f"agent-ram-gate run --profile {profile} --timeout 300 -- {executables[client]}"
    if subagents and client != "claude-code":
        raise ValueError("--subagents is only supported for claude-code")
    if all_tools and matcher is not None:
        raise ValueError("choose either --all-tools or --matcher, not both")
    if matcher is not None:
        if (
            not isinstance(matcher, str)
            or len(matcher) > 128
            or not _MATCHER_RE.fullmatch(matcher)
        ):
            raise ValueError(
                "unsafe hook matcher, use 1 to 128 characters matching"
                " letters, digits, dot, star, underscore, hyphen or pipe"
            )
        effective_matcher = matcher
    elif all_tools:
        effective_matcher = _ALL_TOOLS_MATCHER
    elif subagents:
        effective_matcher = _SUBAGENT_MATCHER
    else:
        effective_matcher = _DEFAULT_MATCHER

    command = f"agent-ram-gate check --profile {profile} --quiet"
    handler = {"type": "command", "command": command, "timeout": 2}
    hooks: dict[str, list[dict[str, object]]] = {
        "PreToolUse": [
            {
                "matcher": effective_matcher,
                "hooks": [handler],
            }
        ]
    }
    if subagents:
        hooks["SubagentStart"] = [
            {
                "matcher": _ALL_TOOLS_MATCHER,
                "hooks": [dict(handler)],
            }
        ]
    return {"hooks": hooks}
