"""On-disk state: tasks.json, runs.jsonl and one log file per run.

Everything lives under ~/.gas (or $GAS_HOME). Stdlib only.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path


def home() -> Path:
    override = os.environ.get("GAS_HOME")
    root = Path(override) if override else Path.home() / ".gas"
    root.mkdir(parents=True, exist_ok=True)
    return root


def tasks_file() -> Path:
    return home() / "tasks.json"


def runs_file() -> Path:
    return home() / "runs.jsonl"


def logs_dir() -> Path:
    d = home() / "logs"
    d.mkdir(exist_ok=True)
    return d


def pid_file() -> Path:
    return home() / "daemon.pid"


def daemon_log() -> Path:
    return home() / "daemon.log"


@contextlib.contextmanager
def lock():
    """Exclusive lock over the state, shared by CLI and daemon.

    fcntl on POSIX, msvcrt on Windows. Not reentrant: never nest it.
    """
    path = home() / ".lock"
    fh = open(path, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            for _ in range(100):  # ~5s
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


def load_tasks() -> list[dict]:
    try:
        return json.loads(tasks_file().read_text("utf-8"))["tasks"]
    except (OSError, ValueError, KeyError):
        return []


def save_tasks(tasks: list[dict]) -> None:
    tmp = tasks_file().with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"version": 1, "tasks": tasks}, indent=2), "utf-8")
    os.replace(tmp, tasks_file())


def next_id(tasks: list[dict]) -> int:
    return max((t["id"] for t in tasks), default=0) + 1


def find_task(tasks: list[dict], ref: str) -> dict | None:
    """Look a task up by id number or by name."""
    if ref.isdigit():
        wanted = int(ref)
        return next((t for t in tasks if t["id"] == wanted), None)
    return next((t for t in tasks if t["name"] == ref), None)


# --- run records (queryable JSON) ---


def append_run(record: dict) -> None:
    with lock(), runs_file().open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def load_runs(task_id: int | None = None, limit: int | None = None) -> list[dict]:
    """Most recent runs first."""
    try:
        lines = runs_file().read_text("utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if task_id is not None and rec.get("task_id") != task_id:
            continue
        out.append(rec)
        if limit and len(out) >= limit:
            break
    return out


def find_run(run_id: str) -> dict | None:
    return next((r for r in load_runs() if r.get("run_id") == run_id), None)


def update_run(run_id: str, **fields) -> None:
    """Rewrite a single run's line. Called when a run closes."""
    with lock():
        _update_run_locked(run_id, fields)


def _update_run_locked(run_id: str, fields: dict) -> None:
    path = runs_file()
    try:
        lines = path.read_text("utf-8").splitlines()
    except OSError:
        return
    for i, line in enumerate(lines):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("run_id") == run_id:
            rec.update(fields)
            lines[i] = json.dumps(rec)
            break
    else:
        return
    tmp = path.with_suffix(".jsonl.tmp")
    tmp.write_text("\n".join(lines) + "\n", "utf-8")
    os.replace(tmp, path)


def log_path(task: dict, run_id: str) -> Path:
    d = logs_dir() / f"{task['id']}-{task['name']}"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{run_id}.log"


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()
