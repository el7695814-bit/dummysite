"""Only one copy runs. A second launch can ask the running copy to show its window.

Uses two named Windows kernel objects:
- a mutex: a second copy finds it already exists and knows it is not the first;
- an auto-reset event: a second launch sets it, and the running copy checks it regularly.

All handles are declared with explicit argument and return types (HANDLE is pointer-sized),
and they are closed by close(). If the named objects cannot be created, the program
behaves as the only copy instead of failing to start.
"""

from __future__ import annotations

import ctypes
import os
from typing import Optional

MUTEX_NAME = "DummySiteSingleInstance"
EVENT_NAME = "DummySiteShowWindow"
ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0

_kernel = None


def _kernel32():
    """kernel32 with declared argument and return types, loaded once (Windows only)."""
    global _kernel
    if _kernel is not None:
        return _kernel
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = wintypes.HANDLE
    k.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateMutexW.restype = handle
    k.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateEventW.restype = handle
    k.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenEventW.restype = handle
    k.SetEvent.argtypes = [handle]
    k.SetEvent.restype = wintypes.BOOL
    k.WaitForSingleObject.argtypes = [handle, wintypes.DWORD]
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.CloseHandle.argtypes = [handle]
    k.CloseHandle.restype = wintypes.BOOL
    _kernel = k
    return k


class Singleton:
    def __init__(self) -> None:
        self.is_first = True
        self._mutex: Optional[int] = None
        self._event: Optional[int] = None
        if os.name != "nt":
            return
        try:
            k = _kernel32()
            self._mutex = k.CreateMutexW(None, False, MUTEX_NAME)
            if not self._mutex:
                raise OSError(ctypes.get_last_error(), "CreateMutexW failed")
            already_running = ctypes.get_last_error() == ERROR_ALREADY_EXISTS
            self.is_first = not already_running
            if self.is_first:
                self._event = k.CreateEventW(None, False, False, EVENT_NAME)
                if not self._event:
                    raise OSError(ctypes.get_last_error(), "CreateEventW failed")
        except OSError:
            # Could not set up the named objects: behave as the only copy and release what was opened.
            self.close()
            self.is_first = True

    def ask_existing_to_show(self) -> bool:
        """Called by a second launch. Returns True if the running copy was asked to show."""
        if os.name != "nt":
            return False
        k = _kernel32()
        handle = k.OpenEventW(EVENT_MODIFY_STATE, False, EVENT_NAME)
        if not handle:
            return False
        try:
            return bool(k.SetEvent(handle))
        finally:
            k.CloseHandle(handle)

    def show_requested(self) -> bool:
        """Called regularly by the running copy. Auto-reset: one request gives one True."""
        if not self._event:
            return False
        return _kernel32().WaitForSingleObject(self._event, 0) == WAIT_OBJECT_0

    def close(self) -> None:
        """Release the handles. Safe to call more than once."""
        if os.name == "nt" and _kernel is not None:
            k = _kernel32()
            for handle in (self._event, self._mutex):
                if handle:
                    k.CloseHandle(handle)
        self._event = None
        self._mutex = None
