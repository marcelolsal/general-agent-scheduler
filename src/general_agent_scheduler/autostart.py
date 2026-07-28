"""Start the daemon at login: launchd (macOS), systemd --user (Linux), Startup folder (Windows)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

LABEL = "io.github.general-agent-scheduler"
SERVICE = "general-agent-scheduler.service"


def _daemon_argv() -> list[str]:
    return [sys.executable, "-m", "general_agent_scheduler", "daemon"]


def _unit_path() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    if sys.platform == "win32":
        return (
            Path(os.environ["APPDATA"])
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / "Startup"
            / "general-agent-scheduler.cmd"
        )
    return Path.home() / ".config" / "systemd" / "user" / SERVICE


def enabled() -> bool:
    return _unit_path().exists()


def path() -> Path:
    return _unit_path()


def enable() -> str:
    target = _unit_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    python, module = _daemon_argv()[0], "general_agent_scheduler"
    log = Path(os.environ.get("GAS_HOME", Path.home() / ".gas")) / "daemon.log"

    if sys.platform == "darwin":
        args = "".join(f"\n    <string>{a}</string>" for a in _daemon_argv())
        target.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0"><dict>\n'
            f"  <key>Label</key><string>{LABEL}</string>\n"
            f"  <key>ProgramArguments</key><array>{args}\n  </array>\n"
            "  <key>RunAtLoad</key><true/>\n"
            "  <key>KeepAlive</key><true/>\n"
            f"  <key>StandardOutPath</key><string>{log}</string>\n"
            f"  <key>StandardErrorPath</key><string>{log}</string>\n"
            "</dict></plist>\n",
            "utf-8",
        )
        subprocess.run(["launchctl", "unload", str(target)], capture_output=True, check=False)
        subprocess.run(["launchctl", "load", str(target)], capture_output=True, check=False)
    elif sys.platform == "win32":
        target.write_text(f'@echo off\r\nstart "" /b "{python}" -m {module} daemon\r\n', "utf-8")
    else:
        target.write_text(
            "[Unit]\nDescription=general-agent-scheduler daemon\n\n"
            f"[Service]\nExecStart={python} -m {module} daemon\nRestart=always\n\n"
            "[Install]\nWantedBy=default.target\n",
            "utf-8",
        )
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)
        subprocess.run(
            ["systemctl", "--user", "enable", "--now", SERVICE], capture_output=True, check=False
        )
    return str(target)


def disable() -> bool:
    target = _unit_path()
    if not target.exists():
        return False
    if sys.platform == "darwin":
        subprocess.run(["launchctl", "unload", str(target)], capture_output=True, check=False)
    elif sys.platform != "win32":
        subprocess.run(
            ["systemctl", "--user", "disable", "--now", SERVICE], capture_output=True, check=False
        )
    target.unlink()
    return True
