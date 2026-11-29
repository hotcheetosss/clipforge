"""Start ClipForge silently with Windows (a .vbs launcher in the user's Startup folder)."""
import os
import sys
from pathlib import Path

from .config import ROOT

STARTUP = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
LINK = STARTUP / "ClipForge.vbs"


def _pythonw():
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return str(w if w.exists() else exe)


def launcher_text(open_browser: bool) -> str:
    args = f'"{ROOT / "app.py"}"' + ("" if open_browser else " --no-browser")
    cmd = f'"{_pythonw()}" {args}'.replace('"', '""')
    return (f'Set sh = CreateObject("WScript.Shell")\r\n'
            f'sh.CurrentDirectory = "{ROOT}"\r\n'
            f'sh.Run "{cmd}", 0, False\r\n')


def enabled() -> bool:
    return LINK.exists()


def set_enabled(on: bool) -> bool:
    if os.name != "nt":
        return False
    if on:
        STARTUP.mkdir(parents=True, exist_ok=True)
        LINK.write_text(launcher_text(False), encoding="utf-8", newline="")
    elif LINK.exists():
        LINK.unlink()
    return enabled()


def write_desktop_launcher():
    """ClipForge.vbs next to app.py: double-click = start hidden + open the dashboard."""
    p = ROOT / "ClipForge.vbs"
    p.write_text(launcher_text(True), encoding="utf-8", newline="")
    return p
