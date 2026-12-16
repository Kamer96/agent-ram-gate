# Contributing

Use Python 3.10 or later. In a fresh virtual environment, run

```sh
python -m pip install -e ".[dev]"
ruff check src tests
ruff format --check src tests
pytest -q
agent-ram-gate status --json
```

All runtime code must use only the Python standard library. Tests use isolated
state directories and small, bounded allocations. Set `AGENT_RAM_GATE_DIR` to
a fresh private directory when experimenting. Keep fixtures synthetic and
remove account identifiers, absolute machine paths and credentials from logs.

## Changes

1. Reproduce the issue with a focused test. Use a mock backend for deterministic
   memory pressure and real processes to test file coordination.
2. Keep the read-only hook path independent of the queue lock. Document any
   change to state format, admission semantics, resource limits or exit codes.
3. Include the operating systems and Python versions exercised, commands and
   results. Report skipped checks and avoid performance claims based on one run.

## Maintainers

The release workflow checks a matching version tag, runs the test matrix and
builds the wheel and source distribution. Configure a protected `pypi` environment
and PyPI Trusted Publisher for `publish.yml` before pushing a release tag.
Restrict tag creation to maintainers. Only the upload job requests OIDC access.
