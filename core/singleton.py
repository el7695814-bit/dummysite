"""Only one copy runs. A second launch can ask the running copy to show its window.

Uses two named Windows objects:
- a mutex, so a second copy can tell that one is already running;
- an event, which a second launch sets, and the running copy checks regularly.
On systems without these APIs, the program simply behaves as the only copy.
"""

from __future__ import annotations

import ctypes

MUTEX_NAME = "DummySiteSingleInstance"
EVENT_NAME = "DummySiteShowWindow"
ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0


class Singleton:
    def __init__(self) -> None:
        self.is_first = True
        self._event = None
        try:
            kernel = ctypes.windll.kernel32
        except AttributeError:
            return
        kernel.CreateMutexW(None, False, MUTEX_NAME)
        self.is_first = kernel.GetLastError() != ERROR_ALREADY_EXISTS
        if self.is_first:
            self._event = kernel.CreateEventW(None, False, False, EVENT_NAME)

    def ask_existing_to_show(self) -> None:
        try:
            kernel = ctypes.windll.kernel32
        except AttributeError:
            return
        handle = kernel.OpenEventW(EVENT_MODIFY_STATE, False, EVENT_NAME)
        if handle:
            kernel.SetEvent(handle)
            kernel.CloseHandle(handle)

    def show_requested(self) -> bool:
        if not self._event:
            return False
        return ctypes.windll.kernel32.WaitForSingleObject(self._event, 0) == WAIT_OBJECT_0
