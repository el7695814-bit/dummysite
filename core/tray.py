"""System tray icon. Needs pystray and pillow (included automatically in the EXE build).

The tray callbacks run on the tray thread, so the interface never calls Tk from there.
"""

from __future__ import annotations

import threading
from typing import Callable, Optional


class TrayIcon:
    def __init__(self, on_show: Callable[[], None], on_quit: Callable[[], None],
                 on_toggle: Optional[Callable[[], None]] = None):
        self._on_show = on_show
        self._on_quit = on_quit
        self._on_toggle = on_toggle
        self._icon = None

    @staticmethod
    def available() -> bool:
        try:
            import pystray  # noqa: F401
            from PIL import Image  # noqa: F401
            return True
        except ImportError:
            return False

    def start(self) -> None:
        if self._icon is not None:
            return
        import pystray
        from PIL import Image, ImageDraw

        image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(image).ellipse((4, 4, 60, 60), fill=(79, 70, 229, 255))
        items = [pystray.MenuItem("הצג", lambda _icon, _item: self._on_show(), default=True)]
        if self._on_toggle is not None:
            items.append(pystray.MenuItem("הפעל / עצור שירות", lambda _icon, _item: self._on_toggle()))
        items.append(pystray.MenuItem("יציאה", lambda _icon, _item: self._on_quit()))
        self._icon = pystray.Icon("DummySite", image, "תוכן דמה", pystray.Menu(*items))
        threading.Thread(target=self._icon.run, daemon=True).start()

    def stop(self) -> None:
        icon = self._icon
        self._icon = None
        if icon is not None:
            icon.stop()
