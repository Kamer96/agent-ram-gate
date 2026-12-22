# agent-ram-gate

[![CI](https://github.com/Kamer96/agent-ram-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/Kamer96/agent-ram-gate/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/agent-ram-gate.svg)](https://pypi.org/project/agent-ram-gate/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Dependencies: zero](https://img.shields.io/badge/dependencies-zero-brightgreen.svg)](pyproject.toml)

**Run more AI coding agents on one machine without triggering OOM stampedes.**

`agent-ram-gate` is a zero-dependency, cross-platform **memory admission control** and **anti-thundering-herd FIFO scheduler** for parallel AI coding agents (`Claude Code`, `OpenAI Codex CLI`, local subagent swarms, test runners, and build workers).

When 5–10 agents check available RAM at the same millisecond, every single one sees the same free memory, launches simultaneously, and crashes the workstation minutes later once its runtime, MCP servers, or test suite finish allocating. `agent-ram-gate` solves this launch stampede with atomic cross-process memory reservations (`rampup_sec`), FIFO queuing with anti-starvation backfill, automatic dead-PID recovery, and a `<50 ms` non-blocking `check` command built specifically for `PreToolUse` hooks.

![Peak concurrent payload with and without agent-ram-gate](https://raw.githubusercontent.com/Kamer96/agent-ram-gate/main/docs/benchmark.svg)

---

## Why `agent-ram-gate`?

- **Zero runtime dependencies** — pure Python 3.10+ standard library only.
- **Cross-platform memory backend** — Windows (`GlobalMemoryStatusEx` physical + commit limits), Linux (`/proc/meminfo` `MemAvailable` + `cgroups v2` `memory.max`/`memory.current`), macOS (`sysctl` + `vm_stat` + `memory_pressure`), and Docker/WSL limit awareness.
- **Anti-thundering-herd ramp-up reservations** — charges estimated memory (`est_gb`) for `rampup_sec` after launch so simultaneous spawns cannot double-spend the same free RAM.
- **Hook-safe `check` vs queuing `run`** — `check` exits immediately (`0` admitted, `2` denied) so `PreToolUse` hooks never hit client timeouts; `run` queues in FIFO order, renews leases via heartbeat, and releases cleanly on exit.
- **Built-in diagnostics & reproducible benchmark** — `explain` shows exactly why a job is waiting and which PID holds capacity; `benchmark` runs a safe local before/after comparison and outputs Markdown + SVG.

---

## Quickstart

```bash
# Run directly without permanent install (uvx)
uvx agent-ram-gate status

# Or install from PyPI / editable source
pip install agent-ram-gate
```

Inspect live host memory pressure and queue state:

```bash
agent-ram-gate status
agent-ram-gate explain
agent-ram-gate explain --json
agent-ram-gate status --json
agent-ram-gate status --format prometheus
```

`explain` shows how long each queued job has waited and how soon it will
prevent smaller jobs from passing it. In JSON, `queue[].boost_remaining_sec`
counts down to zero at `max_wait_boost_sec` (30 seconds by default).
Setting the threshold to zero means strict FIFO: protection is immediate.
This timer is not an estimate of when the job will start.

Run a memory-heavy agent or build command through the FIFO admission gate:

```bash
agent-ram-gate run --profile cli_agent --timeout 300 -- codex exec "..."
agent-ram-gate run --profile heavy_cmd --max-used-gb 48 -- pytest -n auto
```

Run a fast, non-blocking check inside a hook (exits `0` if admitted, `2` if over cap):

```bash
agent-ram-gate check --profile cli_agent --quiet
```

For unattended cleanup, see [periodic pruning with systemd or launchd](docs/periodic-prune.md).

---

## Built-in Profiles

| Profile | `est_gb` | `rampup_sec` | `max_lease_sec` | Intended use |
|---|---:|---:|---:|---|
| `light_subagent` | `0.5` | `15` | `600` | Lightweight LLM / research subagents |
| `browser_agent` | `1.2` | `25` | `900` | Headless browser / Playwright / CDP workers |
| `heavy_cmd` | `1.6` | `20` | `1800` | Compilers, test runners, renderers, bundlers |
| `cli_agent` | `2.2` | `30` | `1200` | Coding CLI agents (`claude`, `codex`) with child processes |

Override estimates or ceilings per command (`--est-gb`, `--max-used-gb`), via environment (`AGENT_RAM_GATE_CAP_GB`, `AGENT_RAM_GATE_DIR`), or via `~/.agent-ram-gate/config.json`.

---

## Run light tests and a heavier build in CI

On one CI runner, give both workers the same temporary `AGENT_RAM_GATE_DIR`.
This Python example uses synthetic commands with estimates in GiB. Replace
the commands and estimates together for your jobs.

```python
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory

with TemporaryDirectory() as state:
    env = dict(os.environ, AGENT_RAM_GATE_DIR=state)

    def gate(*args, check=True):
        return subprocess.run(["agent-ram-gate", *args], env=env, check=check)

    def worker(label, estimate, code):
        size = ["--est-gb", estimate]
        result = gate("check", *size, "--quiet", check=False)
        if result.returncode == 2:
            gate("explain", *size)
        else:
            result.check_returncode()
        gate("run", *size, "--label", label, "--timeout", "60", "--", sys.executable, "-c", code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        tests = pool.submit(worker, "tests", "0.05", "assert sum([1, 2]) == 3")
        build = pool.submit(worker, "build", "0.5", "compile('x = 1', 'demo', 'exec')")
        tests.result()
        build.result()
```

A `check` exit code of `2` triggers `explain` so the CI log shows reservations
and queue order. Even a successful check reserves nothing. Both workers use
`run` to acquire a slot, waiting up to 60 seconds. A timeout or failed command
fails the CI step.

---

## Hook Integration (Claude Code, OpenAI Codex CLI, Cursor & Windsurf)

Generate ready-to-paste hook snippets or launch wrappers:

```bash
# Default PreToolUse hook for Bash
agent-ram-gate hook claude-code

# Gate Bash + Agent/Task tool calls and SubagentStart launches (Claude Code)
agent-ram-gate hook claude-code --subagents

# Gate all PreToolUse tools (.*) or a custom validated matcher pattern
agent-ram-gate hook claude-code --all-tools
agent-ram-gate hook claude-code --matcher "Bash|Agent|Task"

# Queued CLI launch wrappers
agent-ram-gate hook codex --wrapper
agent-ram-gate hook cursor --wrapper
agent-ram-gate hook windsurf --wrapper
```

Example `PreToolUse` + `SubagentStart` hook for Claude Code (`agent-ram-gate hook claude-code --subagents`; fast `check` prevents multi-minute hook timeouts while guarding parallel subagent launches):

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Agent|Task|Bash",
        "hooks": [
          {
            "type": "command",
            "command": "agent-ram-gate check --profile cli_agent --quiet",
            "timeout": 2
          }
        ]
      }
    ],
    "SubagentStart": [
      {
        "matcher": ".*",
        "hooks": [
          {
            "type": "command",
            "command": "agent-ram-gate check --profile cli_agent --quiet",
            "timeout": 2
          }
        ]
      }
    ]
  }
}
```

---

## Python API

Use `agent-ram-gate` directly as a library inside custom orchestrators, MCP servers, or CI workers:

```python
from agent_ram_gate import RamGate, GateConfig, gate

# Context manager (acquires slot, renews heartbeat, releases on exit)
with gate("cli_agent", timeout=120, label="worker-1") as slot:
    run_my_agent_task()

# Explicit RamGate instance with custom cap
ram_gate = RamGate(GateConfig(max_used_gb=48.0))
decision = ram_gate.check("heavy_cmd")
if decision.admitted:
    slot = ram_gate.acquire("heavy_cmd", timeout=60)
    try:
        run_heavy_job()
    finally:
        ram_gate.release(slot.id)
```

---

## Reproducible Local Benchmark

Verify admission control on your own machine with bounded, safe allocations:

```bash
agent-ram-gate benchmark --workers 6 --alloc-mb 48 --hold-sec 0.4 --cap-offset-mb 120 --svg docs/benchmark.svg
agent-ram-gate benchmark --json
```

The benchmark spawns isolated child processes that fault real memory pages in two matched waves:
1. **Ungated stampede** — all workers launch together and exceed the synthetic cap.
2. **`agent-ram-gate`** — workers acquire FIFO reservations and stay within the cap with zero breaches.

> **Benchmark methodology note:** Before running each wave, `agent-ram-gate benchmark` samples live host headroom and freezes that baseline in `MockMemoryBackend` for the gated run so OS page-cache churn and unrelated background processes do not skew the comparison. Every worker still faults real memory pages in an isolated child process, while reservations account for the concurrent worker payloads deterministically against the synthetic cap.

---

## Architecture Overview

```text
  Agent / Hook / Worker
         │
         ▼
  ┌──────────────────────────┐
  │ agent-ram-gate check/run │
  └────────────┬─────────────┘
               │ atomic cross-platform file lock (O_CREAT|O_EXCL + stale recovery)
               ▼
  ┌──────────────────────────┐     ┌────────────────────────────────────────┐
  │  MemoryBackend.snapshot  │◄────┤ Win32 / Linux cgroups v2 / macOS vm_stat│
  └────────────┬─────────────┘     └────────────────────────────────────────┘
               │ effective_used = current_used + sum(active rampup reservations)
               ▼
  effective_used + est_gb <= cap_gb?
     ├── YES -> grant slot + start heartbeat lease -> release on exit / dead-PID prune
     └── NO  -> `check` exits 2 (retry hint) | `run` waits in FIFO + anti-starvation backfill
```

---

## Known Limitations & Honest Scope

- **Admission control, not a kernel hard kill switch:** `agent-ram-gate` coordinates *when* processes launch using cooperative reservations and OS memory telemetry. Once a process is running, enforcing a strict per-process memory ceiling requires kernel mechanisms such as Linux `cgroups v2` (`MemoryMax`) or Windows Job Objects.
- **Cooperative adoption:** Processes launched outside `agent-ram-gate` are still observed via host memory counters, but they do not queue behind waiting agents.
- **macOS memory accounting:** macOS aggressively caches reclaimable memory; `agent-ram-gate` combines `sysctl`, `vm_stat`, and `memory_pressure` where available, though macOS pressure signals remain inherently softer than Linux `cgroups v2`.
- **Single-host scope:** State is coordinated on a single machine via local atomic lockfiles (not distributed across hosts).

### Pairing with Hard OS Memory Limits

`agent-ram-gate` controls *when* processes launch cooperatively; pair it with OS-level cgroup or container limits when you also need a hard kernel memory ceiling after launch:

```bash
# Linux (systemd / cgroups v2): queue launch cooperatively, enforce a hard 4 GiB ceiling at the kernel level
agent-ram-gate run --profile heavy_cmd --timeout 300 -- \
  systemd-run --user --scope -p MemoryMax=4G -p MemorySwapMax=0 -- pytest -n auto

# Docker: gate container launches with agent-ram-gate while Docker enforces a hard 4 GiB cgroup limit
agent-ram-gate run --profile cli_agent --timeout 300 -- \
  docker run --rm --memory=4g --memory-swap=4g my-agent-image
```

---

## Contributing & Security

- Read [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), and [GOOD_FIRST_ISSUES.md](GOOD_FIRST_ISSUES.md) for scoped first PRs (OS/container backends, client hook adapters, CI wrappers).
- Report security issues privately via [SECURITY.md](SECURITY.md).
- Licensed under the [MIT License](LICENSE).
