"""Kamer96 | v0.1.0 | Print-only hook examples for two CLI clients.

No settings files are changed. Do not interpolate a tool payload into a shell
command. The admission hint always uses a fixed, validated profile name.
"""

import re


def hook_example(client: str, profile: str = "cli_agent", *, wrapper: bool = False):
    executables = {"claude-code": "claude", "codex": "codex"}
    if client not in executables:
        raise ValueError("unknown hook client")
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}", profile):
        raise ValueError("unsafe hook profile, use letters, digits, dot, underscore or hyphen")
    if wrapper:
        return f"agent-ram-gate run --profile {profile} --timeout 300 -- {executables[client]}"
    command = f"agent-ram-gate check --profile {profile} --quiet"
    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [{"type": "command", "command": command, "timeout": 2}],
                }
            ]
        }
    }
