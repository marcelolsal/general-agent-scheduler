"""Runs a task's command: full log on disk plus a JSON record of the run."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import store


def _spawn_kwargs() -> dict:
    """Detach the child from the daemon, on POSIX and on Windows."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}  # type: ignore[attr-defined]
    return {"start_new_session": True}


def new_run_id(task: dict) -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}-{task['id']}"


def start(task: dict, trigger: str = "schedule") -> tuple[subprocess.Popen, dict]:
    """Launch without blocking. Returns (process, run record)."""
    run_id = new_run_id(task)
    log = store.log_path(task, run_id)
    record = {
        "run_id": run_id,
        "task_id": task["id"],
        "task_name": task["name"],
        "command": task["command"],
        "cwd": task["cwd"],
        "trigger": trigger,
        "started": store.now_iso(),
        "started_ts": time.time(),
        "status": "running",
        "exit_code": None,
        "finished": None,
        "duration_s": None,
        "session_id": None,
        "log": str(log),
    }
    handle = log.open("w", encoding="utf-8", errors="replace")
    handle.write(f"$ {task['command']}\n# cwd: {task['cwd']}\n# {record['started']}\n\n")
    handle.flush()
    try:
        proc = subprocess.Popen(
            task["command"],
            shell=True,
            cwd=task["cwd"] or None,
            stdout=handle,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=os.environ.copy(),
            **_spawn_kwargs(),
        )
    except OSError as exc:
        handle.write(f"\n[gas] could not launch: {exc}\n")
        handle.close()
        record.update(status="failed", exit_code=-1, finished=store.now_iso(), duration_s=0)
        store.append_run(record)
        return None, record  # type: ignore[return-value]
    proc._gas_log_handle = handle  # type: ignore[attr-defined]
    store.append_run(record)
    return proc, record


def finish(record: dict, exit_code: int, proc: subprocess.Popen | None = None) -> dict:
    """Close the log, detect the agent session and update the JSON record."""
    if proc is not None:
        handle = getattr(proc, "_gas_log_handle", None)
        if handle:
            handle.close()
    duration = round(time.time() - record["started_ts"], 1)
    session_id = detect_session(record["cwd"], record["started_ts"])
    fields = {
        "status": "ok" if exit_code == 0 else "failed",
        "exit_code": exit_code,
        "finished": store.now_iso(),
        "duration_s": duration,
        "session_id": session_id,
    }
    record.update(fields)
    store.update_run(record["run_id"], **fields)
    return record


def run_blocking(task: dict, trigger: str = "manual") -> dict:
    """Run and wait. Used by `gas run`."""
    proc, record = start(task, trigger)
    if proc is None:
        return record
    return finish(record, proc.wait(), proc)


# --- agent session detection ----------------------------------------------
# ponytail: mtime heuristic (newest transcript written during the run).
# If the CLIs ever print the session id on stdout, read it from there and drop this.


def _claude_project_dir(cwd: str) -> Path:
    slug = str(Path(cwd).resolve()).replace(os.sep, "-").replace(".", "-").replace(":", "")
    return Path.home() / ".claude" / "projects" / slug


def _newest_since(directory: Path, since: float, pattern: str = "*.jsonl") -> Path | None:
    try:
        files = [p for p in directory.rglob(pattern) if p.stat().st_mtime >= since - 2]
    except OSError:
        return None
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def detect_session(cwd: str, started_ts: float) -> str | None:
    """Id of the claude (or codex) session this run left behind, when identifiable."""
    if cwd:
        found = _newest_since(_claude_project_dir(cwd), started_ts)
        if found:
            return found.stem
    found = _newest_since(Path.home() / ".codex" / "sessions", started_ts, "rollout-*.jsonl")
    if found:
        return found.stem
    return None


def resume_command(record: dict) -> list[str] | None:
    """Command that reopens the session left by that run."""
    session = record.get("session_id")
    if not session:
        return None
    if session.startswith("rollout-"):
        return ["codex", "resume", "--last"]
    return ["claude", "--resume", session]
