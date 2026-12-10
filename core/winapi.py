"""Typed wrappers around Windows API calls. Importing this module is safe on any system.

Every function declares its argument and return types, so pointer-sized values (handles,
HINSTANCE) are never truncated on 64-bit Windows.
"""

from __future__ import annotations

import ctypes
import os


def is_admin() -> bool:
    if os.name != "nt":
        return False
    from ctypes import wintypes

    try:
        shell = ctypes.WinDLL("shell32")
        shell.IsUserAnAdmin.argtypes = []
        shell.IsUserAnAdmin.restype = wintypes.BOOL
        return bool(shell.IsUserAnAdmin())
    except OSError:
        return False


def shell_execute_runas(exe: str, params: str, cwd: str) -> bool:
    """Ask Windows to start exe elevated. True if the request was accepted (result above 32)."""
    if os.name != "nt":
        return False
    from ctypes import wintypes

    shell = ctypes.WinDLL("shell32", use_last_error=True)
    fn = shell.ShellExecuteW
    fn.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                   wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
    # HINSTANCE is pointer-sized. c_void_p keeps the full value, so the comparison is correct on 64-bit.
    fn.restype = ctypes.c_void_p
    result = fn(None, "runas", exe, params or None, cwd, 1)
    return (result or 0) > 32
