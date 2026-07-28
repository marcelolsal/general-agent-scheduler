"""The daemon: wakes every few seconds, launches what is due, reaps what finished.

One process, one state file, same code on macOS, Linux and Windows.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime

from . import printer, runner, schedule, store

TICK_SECONDS = 5


# --- process control (portable) -------------------------------------------


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(  # type: ignore[attr-defined]
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if not handle:
            return False
        exit_code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))  # type: ignore[attr-defined]
        ctypes.windll.kernel32.CloseHandle(handle)  # type: ignore[attr-defined]
        return exit_code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def running_pid() -> int | None:
    try:
        pid = int(store.pid_file().read_text("utf-8").strip())
    except (OSError, ValueError):
        return None
    if pid_alive(pid):
        return pid
    store.pid_file().unlink(missing_ok=True)
    return None


def start_background() -> int:
    """Start the daemon detached from this terminal."""
    existing = running_pid()
    if existing:
        return existing
    log = store.daemon_log().open("a", encoding="utf-8", errors="replace")
    kwargs: dict = {}
    if sys.platform == "win32":
        DETACHED_PROCESS = 0x00000008
        kwargs["creationflags"] = DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        [sys.executable, "-m", "general_agent_scheduler", "daemon"],
        stdout=log,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        **kwargs,
    )
    for _ in range(40):  # the child writes its own pidfile
        time.sleep(0.05)
        pid = running_pid()
        if pid:
            return pid
    return proc.pid


def stop() -> bool:
    pid = running_pid()
    if not pid:
        return False
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    for _ in range(100):  # ~10s, enough to close open runs
        if not pid_alive(pid):
            break
        time.sleep(0.1)
    else:
        if sys.platform != "win32":
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
    store.pid_file().unlink(missing_ok=True)
    return True


# --- loop -----------------------------------------------------------------


def _already_running(task: dict) -> bool:
    """A task never overlaps itself: if the previous run is still alive, skip this one."""
    last = store.load_runs(task["id"], limit=1)
    return bool(last) and last[0]["status"] == "running"


def _claim_due(now: datetime) -> list[dict]:
    """Under the lock: mark due tasks as run and return them."""
    with store.lock():
        tasks = store.load_tasks()
        due = [t for t in tasks if schedule.is_due(t, now) and not _already_running(t)]
        for task in due:
            task["last_run"] = now.replace(microsecond=0).isoformat()
            task["runs_done"] = task.get("runs_done", 0) + 1
        if due:
            store.save_tasks(tasks)
    return due


def _supervise(proc: subprocess.Popen, record: dict) -> None:
    """Wait for the process and close its record. One thread per run: exact durations."""
    code = proc.wait()
    runner.finish(record, code, proc)
    mark = "ok" if code == 0 else f"exit {code}"
    print(f"[{store.now_iso()}] done #{record['task_id']} {record['task_name']} ({mark})", flush=True)


def tick(active: list[dict]) -> list[dict]:
    """One cycle: launch what is due, return the runs still open."""
    still = [r for r in active if r["status"] == "running"]
    for task in _claim_due(datetime.now()):
        proc, record = runner.start(task)
        print(f"[{store.now_iso()}] run  #{task['id']} {task['name']}: {task['command']}", flush=True)
        if proc is not None:
            threading.Thread(target=_supervise, args=(proc, record), daemon=True).start()
            still.append(record)
    return still


def loop() -> int:
    store.pid_file().write_text(str(os.getpid()), "utf-8")
    stopping = threading.Event()  # cuts the wait short instead of sitting out the tick

    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())

    print(f"[{store.now_iso()}] daemon up (pid {os.getpid()})", flush=True)
    active: list[dict] = []
    try:
        while not stopping.is_set():
            try:
                active = tick(active)
            except Exception as exc:  # one bad task must not take the scheduler down
                printer.error(f"[{store.now_iso()}] tick error: {exc}")
            stopping.wait(TICK_SECONDS)
    finally:
        for record in active:  # leave a trace of whatever was cut short
            if record["status"] == "running":
                store.update_run(record["run_id"], status="orphaned", finished=store.now_iso())
        store.pid_file().unlink(missing_ok=True)
        print(f"[{store.now_iso()}] daemon down", flush=True)
    return 0
