import tempfile
import unittest
from pathlib import Path

from core.banner import inject
from core.registry import CONTENT_TYPES, Registry, RegistryError, content_type_for
from core.singleton import Singleton


class FormatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.reg = Registry(self.root / "data")

    def _file(self, name, text="x"):
        p = self.root / name
        p.write_text(text, encoding="utf-8")
        return p

    def test_known_types(self):
        self.assertEqual(content_type_for("a.png"), "image/png")
        self.assertEqual(content_type_for("a.json"), "application/json; charset=utf-8")
        self.assertEqual(content_type_for("a.bin"), "application/octet-stream")

    def test_default_text_file_is_served_as_text_not_html(self):
        self.reg.set_default(self._file("page.txt", "hello"))
        self.assertTrue(self.reg.default_path().name.endswith(".txt"))
        self.assertTrue(self.reg.default_content_type().startswith("text/plain"))

    def test_only_one_default_file_kept(self):
        self.reg.set_default(self._file("a.html"))
        self.reg.set_default(self._file("b.json", "{}"))
        self.assertEqual(sorted(p.name for p in self.reg.content_dir.glob("default.*")), ["default.json"])

    def test_unsupported_format_refused(self):
        with self.assertRaises(RegistryError):
            self.reg.set_default(self._file("x.exe", "MZ"))

    def test_domain_image_content_gets_image_type(self):
        self.reg.add("pics.test", content_source=self._file("p.png", "x"))
        self.assertEqual(self.reg.get("pics.test").content_type, "image/png")

    def test_all_listed_formats_have_a_type(self):
        for ext, ctype in CONTENT_TYPES.items():
            self.assertTrue(ctype and "/" in ctype, ext)


class SettingsTests(unittest.TestCase):
    def test_setting_survives_restart(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        reg = Registry(Path(tmp.name) / "d")
        self.assertFalse(reg.get_setting("ca_prompted", False))
        reg.set_setting("ca_prompted", True)
        self.assertTrue(Registry(Path(tmp.name) / "d").get_setting("ca_prompted", False))


class BannerDesignTests(unittest.TestCase):
    def test_new_banner_is_still_injected_before_body_end(self):
        out = inject(b"<html><body><p>x</p></body></html>", "text/html; charset=utf-8")
        self.assertIn(b"dummysite-banner", out)
        self.assertIn("תוכן דמה".encode("utf-8"), out)
        self.assertIn(b"pointer-events:none", out)  # the banner must not block clicks


class SingleInstanceTests(unittest.TestCase):
    def test_on_this_system_the_first_copy_is_always_the_first(self):
        s = Singleton()
        self.assertTrue(s.is_first)
        self.assertFalse(s.show_requested())
        s.ask_existing_to_show()  # must not raise where the Windows API is missing


if __name__ == "__main__":
    unittest.main()
