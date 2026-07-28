"""Minimal check of the scheduling logic and of a run's lifecycle.

    python test_schedule.py
"""

from datetime import datetime, timedelta

from general_agent_scheduler import schedule


def task(**over):
    base = {
        "id": 1,
        "name": "t",
        "command": "true",
        "cwd": "",
        "runs_done": 0,
        "paused": False,
        "times": None,
        "created": "2026-07-27T10:00:00",
        "last_run": None,
    }
    base.update(over)
    return base


def test_parsing():
    assert schedule.parse_duration("30s") == 30
    assert schedule.parse_duration("5m") == 300
    assert schedule.parse_duration("2h") == 7200
    assert schedule.parse_duration("1d") == 86400
    assert schedule.parse_times("18:30,9:00") == ["09:00", "18:30"]
    for bad in ("", "2x", "0m", "-1h"):
        try:
            schedule.parse_duration(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted {bad!r}")
    for bad in ("25:00", "9:60", "nine"):
        try:
            schedule.parse_times(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted {bad!r}")


def test_at_runs_once():
    now = datetime(2026, 7, 27, 12, 0)
    t = task(kind="at", at="2026-07-27T15:00:00", times=1)
    assert schedule.next_run(t, now) == datetime(2026, 7, 27, 15, 0)
    assert not schedule.is_due(t, now)
    assert schedule.is_due(t, datetime(2026, 7, 27, 15, 0, 1))
    # once it has run, it never comes back
    t.update(last_run="2026-07-27T15:00:00", runs_done=1)
    assert schedule.next_run(t, datetime(2026, 7, 27, 16, 0)) is None


def test_every_counts_from_last_run():
    now = datetime(2026, 7, 27, 12, 0)
    t = task(kind="every", every=3600, created="2026-07-27T11:30:00")
    assert schedule.next_run(t, now) == datetime(2026, 7, 27, 12, 30)
    t["last_run"] = "2026-07-27T12:00:00"
    assert schedule.next_run(t, now) == datetime(2026, 7, 27, 13, 0)
    # daemon down for 5h: runs once, does not replay the backlog
    late = datetime(2026, 7, 27, 18, 0)
    assert schedule.next_run(t, late) == late
    assert schedule.is_due(t, late)


def test_daily_multiple_times():
    t = task(kind="daily", daily=["09:00", "18:00"])
    assert schedule.next_run(t, datetime(2026, 7, 27, 8, 0)) == datetime(2026, 7, 27, 9, 0)
    assert schedule.next_run(t, datetime(2026, 7, 27, 9, 1)) == datetime(2026, 7, 27, 18, 0)
    # past the last time of day it rolls over to tomorrow
    assert schedule.next_run(t, datetime(2026, 7, 27, 19, 0)) == datetime(2026, 7, 28, 9, 0)
    # a time that already ran does not fire again within the same minute
    t["last_run"] = "2026-07-27T09:00:00"
    assert schedule.next_run(t, datetime(2026, 7, 27, 9, 0, 2)) == datetime(2026, 7, 27, 18, 0)


def test_paused_and_budget():
    t = task(kind="every", every=60, paused=True)
    assert schedule.next_run(t, datetime.now()) is None
    t = task(kind="every", every=60, times=3, runs_done=3)
    assert schedule.finished(t)
    assert schedule.next_run(t, datetime.now()) is None
    t["runs_done"] = 2
    assert schedule.next_run(t, datetime.now()) is not None


def test_formatting():
    now = datetime(2026, 7, 27, 12, 0)
    assert schedule.human_delta(now + timedelta(minutes=90), now) == "in 1h 30m"
    assert schedule.human_delta(now + timedelta(seconds=30), now) == "in 30s"
    assert schedule.format_duration(7200) == "2h"
    assert schedule.describe(task(kind="daily", daily=["09:00"])).startswith("daily")


def test_logs_follow_waits_for_first_run(tmp_home):
    """`gas logs <task> -f` on a task that never ran waits instead of failing."""
    import os
    import threading
    import time

    os.environ["GAS_HOME"] = str(tmp_home)
    from general_agent_scheduler import cli, store

    pending = task(id=99, name="pending", kind="every", every=60, created=store.now_iso())
    started = {"at": None}

    def first_run_later():
        time.sleep(0.4)
        started["at"] = time.time()
        store.append_run({"run_id": "r99", "task_id": 99, "status": "running", "started": store.now_iso()})

    threading.Thread(target=first_run_later).start()
    record = cli._await_first_run(pending, poll=0.1)
    assert record["run_id"] == "r99"
    assert started["at"] is not None, "returned before the run existed"

    # a task that can never run again must not hang forever
    for dead in (task(id=98, kind="every", every=60, paused=True), task(id=97, kind="every", every=60, times=1, runs_done=1)):
        try:
            cli._await_first_run(dead, poll=0.1)
        except SystemExit:
            pass
        else:
            raise AssertionError("waited on a task that will never run")


def test_run_end_to_end(tmp_home):
    """A real run: log on disk, JSON record, exit code."""
    import os

    os.environ["GAS_HOME"] = str(tmp_home)
    from general_agent_scheduler import runner, store

    t = task(kind="every", every=60, command="echo hello-scheduler && exit 3", cwd=os.getcwd())
    record = runner.run_blocking(t)
    assert record["exit_code"] == 3, record
    assert record["status"] == "failed"
    log = open(record["log"], encoding="utf-8").read()
    assert "hello-scheduler" in log, log
    saved = store.find_run(record["run_id"])
    assert saved and saved["exit_code"] == 3 and saved["status"] == "failed"
    assert store.load_runs(t["id"])[0]["run_id"] == record["run_id"]


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        for name, fn in sorted(globals().items()):
            if name.startswith("test_") and callable(fn):
                fn(tmp) if fn.__code__.co_argcount else fn()
                print(f"ok  {name}")
    print("\nall green")
