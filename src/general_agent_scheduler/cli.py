"""general-agent-scheduler CLI. `gas <command> [args]`."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import autostart, daemon, printer, runner, schedule, store
from .printer import accent, bold_accent, bolded, dimmed, greened, muted, reddened, yellowed

__version__ = "0.1.0"

HELP = f"""usage: gas <command> [args] [options]

General Agent Scheduler -- once/loop scheduling for agent CLIs
(claude, codex, cswap run ...)

Commands:
  gas help                       show this help
  gas add "<command>" <when>     schedule a task
  gas list                       list scheduled tasks
  gas show <id|name>             task detail and its latest runs
  gas rm <id|name>               delete a task
  gas pause <id|name>            hold a task out of the rotation
  gas resume <id|name>           return a task to the rotation
  gas run <id|name>              run a task now, in the foreground
  gas runs [id|name]             run history (JSON on disk)
  gas logs <id|name|run> [-f]    full log of a run (-f waits if it never ran)
  gas open <run>                 reopen the agent session that run left
  gas summary <run>              summarize a run with claude
  gas start                      start the daemon
  gas stop                       stop the daemon
  gas status                     daemon state and upcoming runs
  gas daemon                     run the loop in the foreground (used by start)
  gas autostart on|off           start the daemon at login
  gas upgrade                    self-upgrade to the latest version
  gas version                    installed version

When (pick one):
  --every 30s|5m|2h|1d           every X of time
  --daily 09:00[,18:30]          at those times, every day
  --at "2026-08-01 15:00"|15:00  once

Options for add:
  --times N                      stop after N runs (default: indefinite)
  --name <name>                  short name for the task
  --cwd <path>                   working directory (default: current)
  --paused                       create it paused

Aliases: ls=list  rm=remove  delete  update=upgrade

Examples:
  gas add "claude -p 'review the open PRs'" --daily 09:00,18:00
  gas add "codex exec 'run the tests'" --every 2h --times 5
  gas add "cswap run work -- claude -p 'daily report'" --daily 08:30 --name report
  gas logs report -f

general-agent-scheduler {__version__}"""


# --- helpers ---------------------------------------------------------------


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", text.lower()).strip("-") or "task"


def _resolve_task(ref: str) -> dict:
    task = store.find_task(store.load_tasks(), ref)
    if not task:
        printer.error(f"no such task: {ref!r} (try: gas list)")
        raise SystemExit(1)
    return task


def _resolve_run(ref: str, wait: bool = False) -> dict:
    """Accepts a run_id, or a task id/name (takes its latest run).

    With wait=True, a task that has never run blocks until its first run starts
    instead of erroring out.
    """
    record = store.find_run(ref)
    if record:
        return record
    task = store.find_task(store.load_tasks(), ref)
    if task:
        runs = store.load_runs(task["id"], limit=1)
        if runs:
            return runs[0]
        if wait:
            return _await_first_run(task)
        printer.error(f"task {task['name']!r} has never run yet")
        print(dimmed(f"  wait for it instead: gas logs {ref} -f"))
        raise SystemExit(1)
    printer.error(f"no such run: {ref!r} (try: gas runs)")
    raise SystemExit(1)


def _await_first_run(task: dict, poll: float = 0.5) -> dict:
    """Block until the task's first run shows up, then hand it over to the tailer."""
    due = schedule.next_run(task)
    if due is None:
        reason = "paused" if task.get("paused") else "out of scheduled runs"
        printer.error(f"task {task['name']!r} has never run and is {reason}")
        raise SystemExit(1)
    if daemon.running_pid() is None:
        printer.warning("The daemon is not running, so nothing will fire: gas start")
    print(
        muted(f"waiting for {task['name']} · next {schedule.format_when(due)}")
        + dimmed("  (ctrl-c to stop)"),
        flush=True,  # the wait indicator is useless if it sits in a pipe buffer
    )
    while True:
        runs = store.load_runs(task["id"], limit=1)
        if runs:
            return runs[0]
        time.sleep(poll)


def _status_mark(status: str, exit_code: int | None) -> str:
    if status == "running":
        return yellowed("running")
    if status == "ok":
        return greened("ok")
    if status == "orphaned":
        return yellowed("orphaned")
    return reddened(f"exit {exit_code}")


def _save(mutate) -> None:
    with store.lock():
        tasks = store.load_tasks()
        mutate(tasks)
        store.save_tasks(tasks)


def _ensure_daemon() -> None:
    if daemon.running_pid() is None:
        pid = daemon.start_background()
        print(dimmed(f"  daemon started (pid {pid})"))


# --- commands --------------------------------------------------------------


def cmd_add(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="gas add", add_help=True)
    parser.add_argument("command", help="shell command to run")
    parser.add_argument("--every")
    parser.add_argument("--daily")
    parser.add_argument("--at")
    parser.add_argument("--times", type=int)
    parser.add_argument("--name")
    parser.add_argument("--cwd", default=os.getcwd())
    parser.add_argument("--paused", action="store_true")
    args = parser.parse_args(argv)

    chosen = [k for k in ("every", "daily", "at") if getattr(args, k)]
    if len(chosen) != 1:
        printer.error("pick exactly one: --every, --daily or --at")
        return 1
    if args.times is not None and args.times < 1:
        printer.error("--times must be 1 or more")
        return 1

    task = {
        "kind": chosen[0],
        "command": args.command,
        "cwd": str(Path(args.cwd).expanduser().resolve()),
        "times": args.times,
        "runs_done": 0,
        "paused": args.paused,
        "created": store.now_iso(),
        "last_run": None,
    }
    try:
        if args.every:
            task["every"] = schedule.parse_duration(args.every)
        elif args.daily:
            task["daily"] = schedule.parse_times(args.daily)
        else:
            task["at"] = schedule.parse_at(args.at).isoformat()
            task["times"] = 1
    except ValueError as exc:
        printer.error(str(exc))
        return 1

    with store.lock():
        tasks = store.load_tasks()
        task["id"] = store.next_id(tasks)
        task["name"] = args.name or f"{_slug(args.command.split()[0])}-{task['id']}"
        if store.find_task(tasks, task["name"]):
            printer.error(f"a task named {task['name']!r} already exists")
            return 1
        tasks.append(task)
        store.save_tasks(tasks)

    print(f"{bold_accent('scheduled')} {bolded(task['name'])} {muted('#' + str(task['id']))}")
    print(f"  {dimmed('└')} {schedule.describe(task)}")
    due = schedule.next_run(task)
    if due:
        print(f"  {dimmed('└')} next: {accent(schedule.format_when(due))}")
    if not args.paused:
        _ensure_daemon()
    return 0


def cmd_list(_argv: list[str]) -> int:
    tasks = store.load_tasks()
    if not tasks:
        print(muted("No scheduled tasks. Start with:"))
        print(dimmed('  gas add "claude -p \'hello\'" --every 1h'))
        return 0

    print(bolded("Tasks:"))
    now = datetime.now()
    for task in tasks:
        flags = []
        if task.get("paused"):
            flags.append(yellowed("paused"))
        if schedule.finished(task):
            flags.append(muted("done"))
        suffix = "  " + " ".join(flags) if flags else ""
        print(
            f"  {accent(str(task['id']) + ':')} {bolded(task['name'])} "
            f"{muted('(' + schedule.describe(task) + ')')}{suffix}"
        )
        print(f"     {dimmed('├')} {task['command']}")
        due = schedule.next_run(task, now)
        if due:
            print(f"     {dimmed('├')} next: {accent(schedule.format_when(due, now))}")
        last = store.load_runs(task["id"], limit=1)
        counter = f"{task.get('runs_done', 0)}" + (f"/{task['times']}" if task.get("times") else "")
        tail = ""
        if last:
            tail = (
                f" · last {_status_mark(last[0]['status'], last[0].get('exit_code'))}"
                f" {muted(last[0]['started'].replace('T', ' '))}"
            )
        print(f"     {dimmed('└')} {muted(counter + ' runs')}{tail}")
        print()
    if daemon.running_pid() is None:
        printer.warning("The daemon is not running: gas start")
    return 0


def cmd_show(argv: list[str]) -> int:
    if not argv:
        printer.error("usage: gas show <id|name>")
        return 1
    task = _resolve_task(argv[0])
    print(f"{bold_accent('#' + str(task['id']))} {bolded(task['name'])}")
    print(f"  {muted('command')}   {task['command']}")
    print(f"  {muted('cwd')}       {printer.abbreviate_path(task['cwd'])}")
    print(f"  {muted('schedule')}  {schedule.describe(task)}")
    print(
        f"  {muted('runs')}      {task.get('runs_done', 0)}"
        + (f"/{task['times']}" if task.get("times") else " (indefinite)")
    )
    due = schedule.next_run(task)
    print(f"  {muted('next')}      {accent(schedule.format_when(due)) if due else muted('—')}")
    runs = store.load_runs(task["id"], limit=10)
    if runs:
        print(f"\n{bolded('Latest runs:')}")
        _print_runs(runs)
    return 0


def _print_runs(runs: list[dict]) -> None:
    for rec in runs:
        session = muted(f"  session {rec['session_id'][:12]}") if rec.get("session_id") else ""
        duration = f"{rec['duration_s']}s" if rec.get("duration_s") is not None else "—"
        print(
            f"  {dimmed('●')} {accent(rec['run_id'])}  {_status_mark(rec['status'], rec.get('exit_code'))}"
            f"  {muted(duration)}  {muted(rec['started'].replace('T', ' '))}{session}"
        )


def cmd_runs(argv: list[str]) -> int:
    task_id = None
    if argv and not argv[0].startswith("-"):
        task_id = _resolve_task(argv[0])["id"]
    runs = store.load_runs(task_id, limit=30)
    if not runs:
        print(muted("No runs recorded yet."))
        return 0
    print(bolded("Runs:") + muted(f"  ({store.runs_file()})"))
    _print_runs(runs)
    print(dimmed("\n  gas logs <run>   ·   gas open <run>   ·   gas summary <run>"))
    return 0


def cmd_logs(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="gas logs")
    parser.add_argument("ref", help="run id, or task id/name (latest run)")
    parser.add_argument("-f", "--follow", action="store_true")
    parser.add_argument("-n", "--lines", type=int, default=0, help="only the last N lines")
    args = parser.parse_args(argv)

    record = _resolve_run(args.ref, wait=args.follow)
    path = Path(record["log"])
    if not path.exists():
        printer.error(f"log missing for {record['run_id']} ({path})")
        return 1
    print(muted(f"{path}\n"))
    text = path.read_text("utf-8", errors="replace")
    if args.lines:
        text = "\n".join(text.splitlines()[-args.lines:])
    print(text, end="" if text.endswith("\n") else "\n")
    if not args.follow:
        return 0
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        fh.seek(0, os.SEEK_END)
        try:
            while True:
                chunk = fh.read()
                if chunk:
                    print(chunk, end="", flush=True)
                else:
                    live = store.find_run(record["run_id"])
                    if live is None or live.get("status") != "running":
                        return 0
                time.sleep(0.5)
        except KeyboardInterrupt:
            return 0


def cmd_open(argv: list[str]) -> int:
    if not argv:
        printer.error("usage: gas open <run|id|name>")
        return 1
    record = _resolve_run(argv[0])
    command = runner.resume_command(record)
    if not command:
        printer.error(f"no agent session identified for {record['run_id']}")
        print(dimmed(f"  the full log is still there: gas logs {record['run_id']}"))
        return 1
    if not shutil.which(command[0]):
        printer.error(f"{command[0]} is not on PATH")
        return 1
    print(muted(f"$ {' '.join(command)}  (in {printer.abbreviate_path(record['cwd'])})\n"))
    return subprocess.run(command, cwd=record["cwd"] or None, check=False).returncode


def cmd_summary(argv: list[str]) -> int:
    if not argv:
        printer.error("usage: gas summary <run|id|name>")
        return 1
    record = _resolve_run(argv[0])
    path = Path(record["log"])
    if not path.exists():
        printer.error(f"log missing for {record['run_id']}")
        return 1
    if not shutil.which("claude"):
        printer.error("claude is not on PATH")
        return 1
    log = path.read_text("utf-8", errors="replace")[-20000:]
    prompt = (
        "Summarize in a few lines what this scheduled run did, whether it finished "
        "cleanly, and what deserves a look. Here is its log:\n\n" + log
    )
    print(muted(f"summarizing {record['run_id']}...\n"))
    return subprocess.run(["claude", "-p", prompt], check=False).returncode


def cmd_rm(argv: list[str]) -> int:
    if not argv:
        printer.error("usage: gas rm <id|name>")
        return 1
    task = _resolve_task(argv[0])
    _save(lambda tasks: tasks.remove(next(t for t in tasks if t["id"] == task["id"])))
    print(f"{muted('deleted')} {bolded(task['name'])} {muted('#' + str(task['id']))}")
    return 0


def _set_paused(argv: list[str], paused: bool, verb: str) -> int:
    if not argv:
        printer.error(f"usage: gas {verb} <id|name>")
        return 1
    task = _resolve_task(argv[0])

    def mutate(tasks: list[dict]) -> None:
        next(t for t in tasks if t["id"] == task["id"])["paused"] = paused

    _save(mutate)
    task["paused"] = paused
    print(f"{bold_accent(verb + 'd')} {bolded(task['name'])}")
    due = schedule.next_run(task)
    if due:
        print(f"  {dimmed('└')} next: {accent(schedule.format_when(due))}")
    if not paused:
        _ensure_daemon()
    return 0


def cmd_run(argv: list[str]) -> int:
    if not argv:
        printer.error("usage: gas run <id|name>")
        return 1
    task = _resolve_task(argv[0])
    print(f"{bold_accent('running')} {bolded(task['name'])} {muted(task['command'])}\n")
    record = runner.run_blocking(task)

    def mutate(tasks: list[dict]) -> None:
        live = next(t for t in tasks if t["id"] == task["id"])
        live["runs_done"] = live.get("runs_done", 0) + 1
        live["last_run"] = record["started"]

    _save(mutate)
    print(
        f"\n{_status_mark(record['status'], record.get('exit_code'))} "
        f"{muted(str(record['duration_s']) + 's')}"
    )
    print(dimmed(f"  gas logs {record['run_id']}"))
    return 0 if record["status"] == "ok" else 1


def cmd_start(_argv: list[str]) -> int:
    existing = daemon.running_pid()
    if existing:
        print(muted(f"The daemon is already running (pid {existing})"))
        return 0
    pid = daemon.start_background()
    print(f"{bold_accent('daemon started')} {muted('pid ' + str(pid))}")
    print(dimmed(f"  log: {store.daemon_log()}"))
    return 0


def cmd_stop(_argv: list[str]) -> int:
    if daemon.stop():
        print(bold_accent("daemon stopped"))
        return 0
    print(muted("The daemon was not running"))
    return 0


def cmd_status(_argv: list[str]) -> int:
    pid = daemon.running_pid()
    if pid:
        print(f"{greened('●')} daemon {bolded('up')} {muted('pid ' + str(pid))}")
    else:
        print(f"{reddened('●')} daemon {bolded('down')} {dimmed('· gas start')}")
    print(f"  {muted('state')}      {store.home()}")
    auto = (
        "yes, " + printer.abbreviate_path(str(autostart.path()))
        if autostart.enabled()
        else "no" + dimmed(" · gas autostart on")
    )
    print(f"  {muted('autostart')}  {auto}")

    tasks = [t for t in store.load_tasks() if schedule.next_run(t)]
    if tasks:
        print(f"\n{bolded('Upcoming runs:')}")
        now = datetime.now()
        for task in sorted(tasks, key=lambda t: schedule.next_run(t, now)):  # type: ignore[arg-type]
            due = schedule.next_run(task, now)
            print(
                f"  {dimmed('●')} {accent(schedule.format_when(due, now))}  "
                f"{bolded(task['name'])} {muted(task['command'][:60])}"
            )
    running = [r for r in store.load_runs(limit=20) if r["status"] == "running"]
    if running:
        print(f"\n{bolded('Running now:')}")
        _print_runs(running)
    return 0


def cmd_autostart(argv: list[str]) -> int:
    action = argv[0] if argv else "status"
    if action in ("on", "enable"):
        print(f"{bold_accent('autostart enabled')} {muted(autostart.enable())}")
        daemon.start_background()
        return 0
    if action in ("off", "disable"):
        print(muted("autostart disabled") if autostart.disable() else muted("already disabled"))
        return 0
    print(f"autostart: {'enabled ' + muted(str(autostart.path())) if autostart.enabled() else 'disabled'}")
    return 0


def cmd_upgrade(_argv: list[str]) -> int:
    if not shutil.which("uv"):
        printer.error("uv is required: https://docs.astral.sh/uv/")
        return 1
    print(muted("upgrading general-agent-scheduler..."))
    return subprocess.run(["uv", "tool", "upgrade", "general-agent-scheduler"], check=False).returncode


COMMANDS = {
    "add": cmd_add,
    "list": cmd_list,
    "ls": cmd_list,
    "show": cmd_show,
    "rm": cmd_rm,
    "remove": cmd_rm,
    "delete": cmd_rm,
    "pause": lambda argv: _set_paused(argv, True, "pause"),
    "resume": lambda argv: _set_paused(argv, False, "resume"),
    "run": cmd_run,
    "runs": cmd_runs,
    "logs": cmd_logs,
    "log": cmd_logs,
    "open": cmd_open,
    "summary": cmd_summary,
    "start": cmd_start,
    "stop": cmd_stop,
    "status": cmd_status,
    "daemon": lambda _argv: daemon.loop(),
    "autostart": cmd_autostart,
    "upgrade": cmd_upgrade,
    "update": cmd_upgrade,
    "version": lambda _argv: print(f"general-agent-scheduler {__version__}") or 0,
}


def main(argv: list[str] | None = None) -> int:
    printer.force_utf8_output()
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(HELP)
        return 0
    if argv[0] in ("--version", "-V"):
        print(f"general-agent-scheduler {__version__}")
        return 0
    handler = COMMANDS.get(argv[0])
    if not handler:
        printer.error(f"unknown command: {argv[0]}")
        print(dimmed("  gas help"))
        return 1
    try:
        return handler(argv[1:]) or 0
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
