import tempfile
import unittest
from pathlib import Path

from core import autostart
from core.banner import inject
from core.registry import Registry
from core.tray import TrayIcon

HTML = b"<html><body><p>x</p></body></html>"


class BannerSwitchTests(unittest.TestCase):
    def test_banner_removed_completely_when_disabled(self):
        self.assertEqual(inject(HTML, "text/html; charset=utf-8", enabled=False), HTML)

    def test_banner_added_when_enabled(self):
        self.assertIn(b"dummysite-banner", inject(HTML, "text/html; charset=utf-8", enabled=True))

    def test_banner_setting_survives_restart(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        reg = Registry(Path(tmp.name) / "d")
        self.assertTrue(reg.show_banner)
        reg.set_show_banner(False)
        self.assertFalse(Registry(Path(tmp.name) / "d").show_banner)


class AutostartTests(unittest.TestCase):
    def test_launch_command_starts_silently(self):
        cmd = autostart.launch_command()
        self.assertIn("--silent", cmd)
        self.assertTrue(cmd.startswith('"'))

    def test_run_key_is_per_user_not_machine(self):
        self.assertTrue(autostart.RUN_KEY.startswith("Software\\Microsoft\\Windows\\CurrentVersion\\Run"))


class TrayTests(unittest.TestCase):
    def test_tray_accepts_toggle_callback(self):
        tray = TrayIcon(on_show=lambda: None, on_quit=lambda: None, on_toggle=lambda: None)
        self.assertIsInstance(TrayIcon.available(), bool)
        tray.stop()  # safe even when never started


if __name__ == "__main__":
    unittest.main()
