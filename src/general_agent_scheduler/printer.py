"""Console output: one warm accent, dim secondary text, bold for structure.

Same visual language as cswap. Falls back to plain text when the terminal
doesn't support color.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_RESET = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[2m"

_PALETTES = {
    "dark": {
        "accent": "\033[38;5;173m",  # warm salmon/terracotta
        "muted": "\033[38;5;250m",
        "red": "\033[31m",
        "green": "\033[32m",
        "yellow": "\033[33m",
    },
    "light": {
        "accent": "\033[38;2;149;76;42m",
        "muted": "\033[38;2;99;93;85m",
        "red": "\033[38;2;173;49;40m",
        "green": "\033[38;2;40;110;60m",
        "yellow": "\033[38;2;121;89;17m",
    },
}

_colors_enabled: bool | None = None
_theme = "dark"


def set_theme(name: str) -> None:
    global _theme
    _theme = name if name in _PALETTES else "dark"


def _pal(key: str) -> str:
    return _PALETTES[_theme][key]


def _enable_windows_vt() -> bool:
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_ulong()
        kernel32.GetConsoleMode(handle, ctypes.byref(mode))
        kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        return True
    except Exception:
        return False


def force_utf8_output() -> None:
    """Encode stdout/stderr as UTF-8 so ● ├ └ survive legacy consoles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def colors_enabled() -> bool:
    global _colors_enabled
    if _colors_enabled is None:
        if os.environ.get("NO_COLOR") is not None:
            _colors_enabled = False
        elif os.environ.get("FORCE_COLOR") is not None:
            _colors_enabled = True
        elif not hasattr(sys.stdout, "isatty") or not sys.stdout.isatty():
            _colors_enabled = False
        elif sys.platform == "win32":
            _colors_enabled = _enable_windows_vt()
        else:
            _colors_enabled = os.environ.get("TERM", "") != "dumb"
    return _colors_enabled


def _style(text: str, *codes: str) -> str:
    if not colors_enabled():
        return text
    return f"{''.join(codes)}{text}{_RESET}"


def accent(text: str) -> str:
    return _style(text, _pal("accent"))


def muted(text: str) -> str:
    return _style(text, _pal("muted"))


def dimmed(text: str) -> str:
    return _style(text, _DIM)


def bolded(text: str) -> str:
    return _style(text, _BOLD)


def bold_accent(text: str) -> str:
    return _style(text, _BOLD, _pal("accent"))


def greened(text: str) -> str:
    return _style(text, _pal("green"))


def reddened(text: str) -> str:
    return _style(text, _pal("red"))


def yellowed(text: str) -> str:
    return _style(text, _pal("yellow"))


def error(msg: str) -> None:
    print(_style(msg, _pal("red")), file=sys.stderr)


def warning(msg: str) -> None:
    print(_style(msg, _pal("yellow")))


def abbreviate_path(path: str) -> str:
    home = str(Path.home())
    return "~" + path[len(home):] if path.startswith(home) else path
