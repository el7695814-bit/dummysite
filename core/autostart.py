"""Start DummySite silently when Windows starts.

Uses the current user's Run key, so no administrator rights are needed to enable it.
The program starts with --silent: no window, only the tray icon.
Starting the service itself still needs administrator rights, so that step stays manual.
"""

from __future__ import annotations

import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "DummySite"


def launch_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --silent'
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    launcher = Path(__file__).resolve().parent.parent / "DummySite.pyw"
    return f'"{pyw if pyw.exists() else exe}" "{launcher}" --silent'


def is_enabled() -> bool:
    try:
        import winreg
    except ImportError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, VALUE_NAME)
            return True
    except OSError:
        return False


def enable() -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, launch_command())


def disable() -> None:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, VALUE_NAME)
    except FileNotFoundError:
        pass
