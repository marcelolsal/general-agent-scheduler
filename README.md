# general-agent-scheduler (`gas`)

Once/loop scheduler for agent CLIs. Schedule any command — `claude`, `codex`,
`cswap run <alias> -- ...`, anything — to run at a given time, every X, N times or
indefinitely. Every execution is kept: a full log on disk plus a JSON record you can
query from the same CLI.

macOS, Linux and Windows. No dependencies: Python stdlib only.

```
gas add "claude -p 'review the open PRs'" --daily 09:00,18:00
gas add "codex exec 'run the tests'" --every 2h --times 5
gas add "cswap run work -- claude -p 'daily report'" --daily 08:30 --name report
gas list
```

## Install

```bash
uv tool install general-agent-scheduler   # or: uv tool install git+https://github.com/<user>/general-agent-scheduler
gas autostart on                          # start the daemon at login
```

Update with `gas upgrade`.

## Commands

| Command | What it does |
|---|---|
| `gas add "<cmd>" <when>` | schedule a task |
| `gas list` | tasks, their next run and how the last one went |
| `gas show <id\|name>` | task detail plus its latest runs |
| `gas run <id\|name>` | run a task now, in the foreground |
| `gas pause` / `resume` | hold a task out of / return it to the rotation |
| `gas rm <id\|name>` | delete a task |
| `gas runs [id\|name]` | run history |
| `gas logs <run> [-f]` | full log of a run (`-f` follows it live, and waits if it never ran) |
| `gas open <run>` | reopen the agent session that run left behind |
| `gas summary <run>` | summarize the run with claude |
| `gas start` / `stop` / `status` | daemon control |
| `gas autostart on\|off` | start at login |

Tasks are referenced by number or name. Runs by their `run_id` — or by task id/name,
which picks that task's latest run.

`gas logs <task> -f` on a task that has never run waits for its first run instead of
failing, then streams it as it happens. It refuses to wait on a task that can never fire
(paused, or out of scheduled runs) and warns you if the daemon is down.

## When it runs

Pick one when adding:

- `--every 30s|5m|2h|1d` — every X of time, counted from the last run.
- `--daily 09:00,18:30` — at those times, every day.
- `--at "2026-08-01 15:00"` or `--at 15:00` — once (`15:00` means today, or tomorrow if past).

Plus optional `--times N` to stop after N runs (default: indefinite), `--name`,
`--cwd` (default: current directory) and `--paused`.

Runs missed while the daemon was down are **not** replayed: it runs once and carries on.
A task never overlaps itself either — if the previous run is still alive, the next one is skipped.

## What each run leaves behind

```
~/.gas/
  tasks.json                 the tasks
  runs.jsonl                 one JSON per run: exit code, duration, log path, session
  logs/1-report/<run>.log    full stdout+stderr
  daemon.log
```

`runs.jsonl` is one JSON object per line, meant to be read with `jq` as much as with `gas runs`.

When the command was `claude` or `codex`, the session it left is identified and its id stored:
`gas open <run>` drops you back into that conversation (`claude --resume <id>`), and
`gas summary <run>` gives you a summary without opening it.

## How it works

A single daemon (`gas daemon`) wakes every 5 seconds, checks what is due, launches it detached
and reaps it in its own thread. State lives in JSON behind a lock (`fcntl` on POSIX, `msvcrt`
on Windows) shared by the CLI and the daemon. `gas add` starts the daemon if it wasn't up;
`gas autostart on` writes the launchd plist / systemd user unit / Startup shortcut for your OS.

## Development

```bash
PYTHONPATH=src python3 test_schedule.py     # self-check, no frameworks
PYTHONPATH=src python3 -m general_agent_scheduler list
```

Point `GAS_HOME` at a throwaway directory while testing.

MIT.
