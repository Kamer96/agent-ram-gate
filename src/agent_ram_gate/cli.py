"""Kamer96 | v0.1.0 | Run agent-ram-gate --help for the local CLI.

Reads config and memory counters. Only run/acquire/release/prune mutate gate
state. Benchmark uses separate temporary state and may write a requested SVG.
The command after -- is passed directly to the OS without a shell.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict

from . import __version__
from .gate import RamGate
from .models import ExplainReport, GateConfig


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-ram-gate", description="Coordinate memory-intensive launches on one host."
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name, description in (
        ("status", "Show current pressure and queue depth"),
        ("explain", "Show reservations, queue order and the admission reason"),
        ("check", "Return an immediate hint (0 admitted, 2 denied)"),
        ("run", "Queue, run a child with a renewable lease and forward its exit status"),
        ("acquire", "Reserve for a live PID and print the slot ID"),
        ("release", "Release a slot by ID"),
        ("prune", "Remove expired slots and abandoned waiters"),
        ("hook", "Print hook JSON or a launch wrapper"),
        ("benchmark", "Compare two bounded waves of real allocations"),
        ("version", "Print the package version"),
    ):
        sub = commands.add_parser(
            name, help=description, description=description, allow_abbrev=False
        )
        if name in {"acquire", "run", "release", "prune", "benchmark"}:
            sub.add_argument(
                "--dry-run", action="store_true", help="preview without writes or launch"
            )
        if name not in {"version", "hook", "run"}:
            sub.add_argument("--json", action="store_true", help="emit machine-readable JSON")
        if name in {"check", "status", "explain", "run", "acquire", "hook"}:
            sub.add_argument("--profile", default="cli_agent")
            if name != "hook":
                sub.add_argument("--est-gb", type=float, help="override profile estimate in GiB")
                sub.add_argument(
                    "--max-used-gb", type=float, help="override used memory cap in GiB"
                )
        if name in {"run", "acquire"}:
            sub.add_argument("--label", help="short public label, defaults to profile")
            sub.add_argument(
                "--timeout",
                type=float,
                default=300,
                help="maximum queue wait in seconds, 0 for one attempt",
            )
        if name == "status":
            sub.add_argument(
                "--format",
                choices=["text", "json", "prometheus"],
                help="output format (text, json, or prometheus)",
            )
        if name == "check":
            sub.add_argument(
                "--quiet", action="store_true", help="silent success, denial on stderr"
            )
        elif name == "run":
            sub.add_argument("command", nargs=argparse.REMAINDER, help="-- PROGRAM [ARGS ...]")
        elif name == "acquire":
            sub.add_argument("--pid", type=int, help="process to own the slot, default parent PID")
        elif name == "release":
            sub.add_argument("slot_id")
        elif name == "hook":
            sub.add_argument("client", choices=["claude-code", "codex", "cursor", "windsurf"])
            sub.add_argument("--wrapper", action="store_true", help="show a queued launch command")
            sub.add_argument(
                "--matcher",
                help="override PreToolUse tool matcher pattern (default: Bash)",
            )
            sub.add_argument(
                "--subagents",
                action="store_true",
                help="gate Agent|Task|Bash and SubagentStart launches (claude-code only)",
            )
            sub.add_argument(
                "--all-tools",
                action="store_true",
                help="match all PreToolUse tools (.*)",
            )
        elif name == "benchmark":
            sub.add_argument("--workers", type=int, default=6)
            sub.add_argument("--alloc-mb", type=int, default=48)
            sub.add_argument("--hold-sec", type=float, default=0.5)
            sub.add_argument("--cap-offset-mb", type=int, default=120)
            sub.add_argument("--svg", help="optional .svg chart output")
    return parser


def _json(data) -> None:
    print(json.dumps(data, allow_nan=False, sort_keys=True))


def _prometheus(report: ExplainReport) -> str:
    metrics = (
        (
            "agent_ram_gate_used_gib",
            "Current host memory used in GiB.",
            f"{report.used_gb:g}",
        ),
        (
            "agent_ram_gate_effective_used_gib",
            "Effective memory used including active ramp-up reservations in GiB.",
            f"{report.effective_used_gb:g}",
        ),
        (
            "agent_ram_gate_cap_gib",
            "Configured memory usage cap in GiB.",
            f"{report.cap_gb:g}",
        ),
        (
            "agent_ram_gate_active_slots",
            "Number of active memory gate slots.",
            str(len(report.slots)),
        ),
        (
            "agent_ram_gate_queue_length",
            "Number of waiters currently in the FIFO queue.",
            str(len(report.queue)),
        ),
    )
    lines: list[str] = []
    for name, help_text, value in metrics:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} gauge")
        lines.append(f"{name} {value}")
    return "\n".join(lines)


def _boost_remaining(waited_sec: float, max_wait_boost_sec: float) -> float:
    return max(0.0, max_wait_boost_sec - max(0.0, waited_sec))


def _summary(report: ExplainReport, *, max_wait_boost_sec: float | None = None) -> str:
    mem = report.memory
    lines = [
        f"Memory ({mem.platform})  {report.used_gb:.2f} / {mem.total_gb:.2f} GiB used"
        f"  |  {mem.available_gb:.2f} GiB available",
        f"Effective  {report.effective_used_gb:.2f} GiB"
        f"  |  ramp-up +{report.reserved_gb:.2f} GiB  |  cap {report.cap_gb:.2f} GiB",
        f"Active slots {len(report.slots)}  |  FIFO queue {len(report.queue)}",
    ]
    if max_wait_boost_sec is not None:
        if mem.physical_total_gb is not None and mem.physical_available_gb is not None:
            lines.append(
                f"Physical  {mem.physical_total_gb:.2f} GiB total,"
                f" {mem.physical_available_gb:.2f} GiB available"
            )
        if mem.cgroup_limit_gb is not None:
            lines.append(f"cgroup v2  {mem.cgroup_current_gb:.2f} / {mem.cgroup_limit_gb:.2f} GiB")
        if mem.commit_limit_gb is not None:
            lines.append(f"Commit  {mem.commit_used_gb:.2f} / {mem.commit_limit_gb:.2f} GiB")
        if mem.memory_free_percent is not None:
            lines.append(f"memory_pressure  {mem.memory_free_percent:g}% free")
        for slot in report.slots:
            pending = max(0.0, slot.rampup_until - report.as_of)
            detail = f"+{slot.est_gb:g} GiB for {pending:.2f}s" if pending else "ramp-up ended"
            lines.append(
                f"  PID {slot.pid}  {slot.label}  |  {detail}"
                f"  |  lease {slot.expires_at - report.as_of:.2f}s"
            )
        for pos, entry in enumerate(report.queue, 1):
            waited = report.as_of - entry.queued_at
            remaining = _boost_remaining(waited, max_wait_boost_sec)
            if max_wait_boost_sec == 0:
                protection = "strict FIFO (0.00s)"
            elif remaining == 0:
                protection = "backfill protection active (0.00s)"
            else:
                protection = f"backfill protection in {remaining:.2f}s"
            lines.append(
                f"  #{pos}  PID {entry.pid}  {entry.label}  |  {entry.est_gb:g} GiB"
                f"  |  waiting {waited:.2f}s  |  {protection}"
            )
        eta = report.next_expiry_sec
        lines.append(
            "Next ramp-up or lease expiry  " + (f"{eta:.2f}s" if eta is not None else "none")
        )
        d = report.decision
        lines.append(f"{'ADMIT' if d.admitted else 'WAIT'}  {d.est_gb:g} GiB  |  {d.reason}")
    return "\n".join(lines)


def _run(command: list[str]) -> int:
    import subprocess

    with subprocess.Popen(command) as child:
        try:
            code = child.wait()
        except BaseException:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
            raise
    return code if code >= 0 else 128 - code


def _owner_pid() -> int:
    """Skip short-lived Windows console-script and virtualenv launchers."""
    pid = os.getppid()
    if os.name != "nt":
        return pid
    import ctypes
    from ctypes import wintypes as wt

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("size", wt.DWORD),
            ("usage", wt.DWORD),
            ("pid", wt.DWORD),
            ("heap", ctypes.c_size_t),
            ("module", wt.DWORD),
            ("threads", wt.DWORD),
            ("parent", wt.DWORD),
            ("priority", wt.LONG),
            ("flags", wt.DWORD),
            ("image", wt.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes = [wt.DWORD, wt.DWORD]
    snapshot.restype = wt.HANDLE
    first, following = kernel.Process32FirstW, kernel.Process32NextW
    first.argtypes = following.argtypes = [wt.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    handle = snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if handle == wt.HANDLE(-1).value:
        raise ValueError("could not identify the calling process, specify --pid")
    try:
        entry = ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        parents = {}
        found = first(handle, ctypes.byref(entry))
        while found:
            parents[entry.pid] = entry.parent, entry.image.lower()
            found = following(handle, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(handle)
    # A venv redirector runs exactly one real interpreter. Do not skip
    # subsequent python.exe parents, which may be the actual caller.
    parent, image = parents.get(pid, (0, ""))
    if sys.prefix != sys.base_prefix and image == os.path.basename(sys.executable).lower():
        pid = parent
    parent, image = parents.get(pid, (0, ""))
    if image in ("agent-ram-gate.exe", "py.exe"):
        pid = parent
    return pid


def _dispatch(args: argparse.Namespace) -> int:
    action = args.action
    if action == "version":
        print(__version__)
        return 0
    if action == "hook":
        from .hooks import hook_example

        example = hook_example(
            args.client,
            args.profile,
            wrapper=args.wrapper,
            matcher=args.matcher,
            subagents=args.subagents,
            all_tools=args.all_tools,
        )
        print(example if args.wrapper else json.dumps(example, indent=2))
        return 0
    if action == "benchmark":
        from .benchmark import format_json, format_markdown, run_benchmark

        if args.dry_run:
            if args.json:
                _json(
                    {
                        "dry_run": True,
                        "workers": args.workers,
                        "alloc_mb": args.alloc_mb,
                        "total_mb": args.workers * args.alloc_mb,
                        "hold_sec": args.hold_sec,
                        "cap_offset_mb": args.cap_offset_mb,
                    }
                )
            else:
                print(
                    f"Two waves of {args.workers} workers,"
                    f" {args.workers * args.alloc_mb} MiB per wave"
                )
            return 0
        results = run_benchmark(
            args.workers, args.alloc_mb, args.hold_sec, args.cap_offset_mb, args.svg
        )
        print(format_json(results) if args.json else format_markdown(results))
        return 0

    engine = RamGate(GateConfig.load(max_used_gb=getattr(args, "max_used_gb", None)))
    if action in {"prune", "release"}:
        if args.dry_run:
            print(f"Would {action} without starting any workers")
            return 0
        if action == "prune":
            removed = engine.prune()
            if args.json:
                _json({"removed": removed})
            else:
                print(f"Removed {removed} records")
            return 0
        released = engine.release(args.slot_id)
        if args.json:
            _json({"released": released})
        else:
            print("Released" if released else "Slot not found")
        return 0 if released else 1

    request = {"profile": args.profile, "est_gb": args.est_gb}
    if action in {"status", "explain"}:
        fmt = getattr(args, "format", None)
        if args.json and fmt is not None and fmt != "json":
            raise ValueError(f"--json cannot be combined with --format {fmt}")
        report = engine.explain(**request)
        boost = engine.config.max_wait_boost_sec if action == "explain" else None
        if fmt == "prometheus":
            print(_prometheus(report))
        elif args.json or fmt == "json":
            data = asdict(report)
            if boost is not None:
                data["max_wait_boost_sec"] = boost
                for entry in data["queue"]:
                    waited = report.as_of - entry["queued_at"]
                    entry["boost_remaining_sec"] = _boost_remaining(waited, boost)
            _json(data)
        else:
            print(_summary(report, max_wait_boost_sec=boost))
        return 0
    if action == "check" or args.dry_run:
        d = engine.check(**request)
        if getattr(args, "json", False):
            _json(asdict(d))
        elif not d.admitted:
            print(
                f"WAIT  {d.reason}. Retry in {d.retry_after_sec:.2f}s"
                " or run agent-ram-gate explain.",
                file=sys.stderr,
            )
        elif not getattr(args, "quiet", False):
            print("ADMIT  capacity available")
        return 0 if d.admitted else 2
    request.update(timeout=args.timeout, label=args.label)
    if action == "acquire":
        slot = engine.acquire(**request, pid=_owner_pid() if args.pid is None else args.pid)
        if args.json:
            _json(asdict(slot))
        else:
            print(slot.id)
        return 0

    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        raise ValueError("run needs -- PROGRAM [ARGS ...]")
    with engine.gate(**request):
        return _run(command)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _dispatch(args)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, TypeError, RuntimeError, OverflowError) as exc:
        # Avoid echoing local file paths, executable arguments or OS error details.
        message = (
            str(exc)
            if not isinstance(exc, OSError) or isinstance(exc, TimeoutError)
            else (f"{type(exc).__name__} while accessing a resource or launching a process")
        )
        if getattr(args, "json", False):
            _json({"error": message, "admitted": False})
        else:
            print(f"agent-ram-gate: {message}", file=sys.stderr)
        return 2 if args.action == "check" or isinstance(exc, TimeoutError) else 1
