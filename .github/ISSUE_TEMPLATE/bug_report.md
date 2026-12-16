---
name: Bug report
about: Report reproducible scheduling, memory or CLI behavior
title: "[Bug] "
labels: bug
---

## What happened?

Describe the expected and observed behavior, including the exit status.

## Minimal reproduction

Use synthetic labels, a temporary state directory and a harmless worker.
Include the profile, cap, worker count and order of events.

## Environment

- Package version and Python version
- Operating system and architecture
- Container, WSL or native
- Effective memory, reserved memory and queue depth from `explain`

Remove paths, user names, commands with sensitive arguments, labels and
credentials. For a possible vulnerability, follow SECURITY.md instead.
