"""When each task runs. Local time, stdlib only.

Three shapes, covering "once", "every X" and "at these times of day":
  at    -> one exact moment, once
  every -> every N seconds, counted from the last run
  daily -> at one or more times of day, every day
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

_DURATION = re.compile(r"^(\d+)\s*([smhd])$", re.I)
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(text: str) -> int:
    """'30s' '5m' '2h' '1d' -> seconds."""
    m = _DURATION.match(text.strip())
    if not m:
        raise ValueError(f"invalid interval: {text!r} (use 30s, 5m, 2h, 1d)")
    secs = int(m.group(1)) * _UNITS[m.group(2).lower()]
    if secs <= 0:
        raise ValueError("interval must be greater than zero")
    return secs


def parse_clock(text: str) -> tuple[int, int]:
    """'09:00' -> (9, 0)."""
    m = re.match(r"^(\d{1,2}):(\d{2})$", text.strip())
    if not m:
        raise ValueError(f"invalid time: {text!r} (use HH:MM)")
    hour, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError(f"time out of range: {text!r}")
    return hour, minute


def parse_times(text: str) -> list[str]:
    """'09:00,18:30' -> ['09:00', '18:30'], normalized and sorted."""
    times = []
    for part in text.split(","):
        hour, minute = parse_clock(part)
        times.append(f"{hour:02d}:{minute:02d}")
    if not times:
        raise ValueError("at least one time is required")
    return sorted(set(times))


def parse_at(text: str, now: datetime | None = None) -> datetime:
    """Accepts '2026-08-01T15:00', '2026-08-01 15:00' or 'HH:MM' (today, tomorrow if past)."""
    now = now or datetime.now()
    text = text.strip()
    try:
        hour, minute = parse_clock(text)
    except ValueError:
        pass
    else:
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return target if target > now else target + timedelta(days=1)
    try:
        return datetime.fromisoformat(text.replace(" ", "T")).replace(microsecond=0)
    except ValueError:
        raise ValueError(f"invalid date: {text!r} (use 'YYYY-MM-DD HH:MM' or 'HH:MM')") from None


def finished(task: dict) -> bool:
    """True once the task has used up its run budget."""
    limit = task.get("times")
    return bool(limit) and task.get("runs_done", 0) >= limit


def next_run(task: dict, now: datetime | None = None) -> datetime | None:
    """Next run, or None if the task is done or paused."""
    now = (now or datetime.now()).replace(microsecond=0)
    if task.get("paused") or finished(task):
        return None

    kind = task["kind"]
    last = task.get("last_run")
    last_dt = datetime.fromisoformat(last) if last else None

    if kind == "at":
        return None if last_dt else datetime.fromisoformat(task["at"])

    if kind == "every":
        base = last_dt or datetime.fromisoformat(task["created"])
        due = base + timedelta(seconds=task["every"])
        # If the daemon was down, run once now instead of stampeding the backlog.
        return max(due, now) if due < now else due

    if kind == "daily":
        # Times missed while the daemon was down are skipped: next means next.
        candidates = []
        for day in (0, 1):
            for text in task["daily"]:
                hour, minute = parse_clock(text)
                candidates.append(
                    (now + timedelta(days=day)).replace(
                        hour=hour, minute=minute, second=0, microsecond=0
                    )
                )
        future = [c for c in candidates if c > now and (last_dt is None or c > last_dt)]
        return min(future) if future else None

    raise ValueError(f"unknown schedule kind: {kind!r}")


def is_due(task: dict, now: datetime | None = None) -> bool:
    now = now or datetime.now()
    due = next_run(task, now)
    return due is not None and due <= now


def describe(task: dict) -> str:
    """Short schedule label for listings."""
    kind = task["kind"]
    if kind == "at":
        return f"once · {task['at'].replace('T', ' ')}"
    if kind == "every":
        return f"every {format_duration(task['every'])}"
    return "daily · " + ", ".join(task["daily"])


def format_duration(seconds: int) -> str:
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size and seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def human_delta(target: datetime, now: datetime | None = None) -> str:
    """'in 3h 27m', cswap style."""
    delta = int((target - (now or datetime.now())).total_seconds())
    if delta < 0:
        return "now"
    if delta < 60:
        return f"in {delta}s"
    if delta < 3600:
        return f"in {delta // 60}m"
    if delta < 86400:
        return f"in {delta // 3600}h {(delta % 3600) // 60}m"
    return f"in {delta // 86400}d {(delta % 86400) // 3600}h"


def format_when(target: datetime, now: datetime | None = None) -> str:
    now = now or datetime.now()
    stamp = target.strftime("%H:%M") if target.date() == now.date() else target.strftime("%b %d %H:%M")
    return f"{stamp}  {human_delta(target, now)}"
