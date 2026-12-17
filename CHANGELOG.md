# Changelog

## 0.1.2

- Added `--subagents`, `--all-tools`, and validated `--matcher` options to
  `agent-ram-gate hook` so Claude Code users can gate `Agent|Task|Bash` and
  `SubagentStart` launches in addition to `Bash`.
- Fixed the Python API snippet in `README.md` (`slot.slot_id` -> `slot.id`),
  added CI/Python/MIT/zero-dependencies badges, documented hard OS memory limit
  pairing (`systemd-run`, `docker run`), and added a benchmark methodology note.
- Hardened Windows `state.json` atomic replacement and lock-free read retries
  (`_State.save`/`_State.read`) against transient `PermissionError` contention.
- Added `[project.urls]` metadata in `pyproject.toml` and GitHub community
  health files (`CODE_OF_CONDUCT.md`, pull request template, and issue template
  chooser config).

## 0.1.1

- Fixed macOS memory reporting when `vm_stat` includes extra spaces or tabs.
  Added regression coverage for 16 KiB pages (PR #11, @atom2558).

## 0.1.0

- Added local memory admission with ramp-up reservations, FIFO backfill,
  aging protection and renewable leases.
- Added Windows physical and commit counters, Linux cgroup v2 awareness,
  macOS probes and a configurable mock backend.
- Added Python and command-line APIs, diagnostics, hook examples and a
  bounded subprocess benchmark with Markdown and SVG output.
- Added cross-platform tests and a tag-triggered trusted publishing workflow.
