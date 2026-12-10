"""Stage 1 safety tests: failed changes must never destroy what was there before."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import singleton as singleton_module
from core.hosts import BEGIN, END, HostsError, HostsManager, find_block
from core.registry import Registry, RegistryError, name_problem, to_hostname
from core.singleton import Singleton


def _tmp():
    d = tempfile.TemporaryDirectory()
    return d


class DefaultPageSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _tmp()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.reg = Registry(self.root / "data")
        self.good = self.root / "good.html"
        self.good.write_text("<html>GOOD</html>", encoding="utf-8")
        self.reg.set_default(self.good)

    def _leftover_temp_files(self):
        return [p.name for p in self.reg.content_dir.iterdir() if p.name.startswith(".")]

    def test_missing_source_keeps_previous_default(self):
        with self.assertRaises(RegistryError):
            self.reg.set_default(self.root / "missing.html")
        self.assertEqual(self.reg.default_path().read_text(encoding="utf-8"), "<html>GOOD</html>")
        self.assertEqual(self.reg.default_source(), str(self.good.resolve()))

    def test_unsupported_extension_keeps_previous_default(self):
        bad = self.root / "tool.exe"
        bad.write_bytes(b"MZ")
        with self.assertRaises(RegistryError):
            self.reg.set_default(bad)
        self.assertEqual(self.reg.default_path().read_text(encoding="utf-8"), "<html>GOOD</html>")

    def test_failed_copy_keeps_previous_default_and_leaves_no_temp_file(self):
        new = self.root / "new.html"
        new.write_text("<html>NEW</html>", encoding="utf-8")
        with mock.patch("core.registry.shutil.copyfile", side_effect=OSError("disk error")):
            with self.assertRaises(RegistryError):
                self.reg.set_default(new)
        self.assertEqual(self.reg.default_path().read_text(encoding="utf-8"), "<html>GOOD</html>")
        self.assertEqual(self._leftover_temp_files(), [])

    def test_failed_save_restores_previous_page_and_settings(self):
        new = self.root / "new.html"
        new.write_text("<html>NEW</html>", encoding="utf-8")
        with mock.patch.object(self.reg, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.reg.set_default(new)
        self.assertEqual(self.reg.default_path().read_text(encoding="utf-8"), "<html>GOOD</html>")
        self.assertEqual(self.reg.default_source(), str(self.good.resolve()))
        self.assertEqual(self._leftover_temp_files(), [])

    def test_successful_replace_removes_old_file_of_other_format(self):
        txt = self.root / "page.txt"
        txt.write_text("plain", encoding="utf-8")
        self.reg.set_default(txt)
        names = sorted(p.name for p in self.reg.content_dir.glob("default.*"))
        self.assertEqual(names, ["default.txt"])

    def test_clearing_default_removes_it(self):
        self.reg.set_default(None)
        self.assertIsNone(self.reg.default_path())
        self.assertIsNone(self.reg.default_source())


class DomainContentSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _tmp()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.reg = Registry(self.root / "data")
        self.first = self.root / "first.html"
        self.first.write_text("<html>FIRST</html>", encoding="utf-8")
        self.reg.add("shop.test", content_source=self.first)
        self.second = self.root / "second.html"
        self.second.write_text("<html>SECOND</html>", encoding="utf-8")

    def _content_bytes(self):
        return (self.reg.content_dir / self.reg.get("shop.test").content_file).read_text(encoding="utf-8")

    def test_failed_copy_keeps_old_content_and_entry(self):
        before = self.reg.get("shop.test").content_file
        with mock.patch("core.registry.shutil.copyfile", side_effect=OSError("disk error")):
            with self.assertRaises(RegistryError):
                self.reg.set_content("shop.test", self.second)
        self.assertEqual(self.reg.get("shop.test").content_file, before)
        self.assertEqual(self._content_bytes(), "<html>FIRST</html>")

    def test_failed_save_restores_old_content_file_and_entry(self):
        before_name = self.reg.get("shop.test").content_file
        with mock.patch.object(self.reg, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.reg.set_content("shop.test", self.second)
        self.assertEqual(self.reg.get("shop.test").content_file, before_name)
        self.assertEqual(self._content_bytes(), "<html>FIRST</html>")
        self.assertEqual(self.reg.get("shop.test").source_path, str(self.first.resolve()))

    def test_successful_replace_keeps_the_new_content(self):
        self.reg.set_content("shop.test", self.second)
        self.assertEqual(self._content_bytes(), "<html>SECOND</html>")

    def test_add_with_failing_copy_leaves_no_entry_behind(self):
        with mock.patch("core.registry.shutil.copyfile", side_effect=OSError("disk error")):
            with self.assertRaises(RegistryError):
                self.reg.add("other.test", content_source=self.second)
        self.assertIsNone(self.reg.get("other.test"))
        self.assertEqual([e.domain for e in self.reg.all()], ["shop.test"])

    def test_add_with_failing_save_leaves_no_entry_and_no_file(self):
        real_save = self.reg.save
        calls = {"n": 0}

        def failing_once():
            calls["n"] += 1
            raise OSError("disk full")

        with mock.patch.object(self.reg, "save", side_effect=failing_once):
            with self.assertRaises(OSError):
                self.reg.add("other.test", content_source=self.second)
        self.assertIsNone(self.reg.get("other.test"))
        self.assertFalse(any(p.name.startswith("other.test") for p in self.reg.content_dir.iterdir()))
        real_save()

    def test_rename_with_failing_save_restores_name_and_file(self):
        before_file = self.reg.get("shop.test").content_file
        with mock.patch.object(self.reg, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.reg.rename("shop.test", "renamed.test")
        self.assertIsNotNone(self.reg.get("shop.test"))
        self.assertIsNone(self.reg.get("renamed.test"))
        self.assertEqual(self.reg.get("shop.test").content_file, before_file)
        self.assertEqual(self._content_bytes(), "<html>FIRST</html>")

    def test_remove_with_failing_save_keeps_entry_and_file(self):
        before_file = self.reg.get("shop.test").content_file
        with mock.patch.object(self.reg, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.reg.remove("shop.test")
        self.assertIsNotNone(self.reg.get("shop.test"))
        self.assertEqual(self.reg.get("shop.test").content_file, before_file)
        self.assertEqual(self._content_bytes(), "<html>FIRST</html>")

    def test_two_domains_never_share_a_content_file(self):
        self.reg.add("shop.test.site", content_source=self.second)
        files = {e.content_file for e in self.reg.all()}
        self.assertEqual(len(files), 2)


class NameValidationTests(unittest.TestCase):
    def test_control_and_nul_characters_are_refused(self):
        for bad in ("shop\x00.test", "shop\x01.test", "shop\x7f.test", "shop\x1f.test"):
            self.assertIsNotNone(name_problem(bad), repr(bad))
            self.assertIsNone(to_hostname(bad), repr(bad))

    def test_empty_labels_are_refused(self):
        for bad in ("a..b", ".shop.test", "shop.test.", "..", "a."):
            self.assertIsNone(to_hostname(bad), repr(bad))

    def test_overlong_label_is_refused(self):
        self.assertIsNone(to_hostname("a" * 64 + ".test"))
        self.assertIsNotNone(to_hostname("a" * 63 + ".test"))

    def test_overlong_name_is_refused(self):
        self.assertIsNone(to_hostname(".".join(["a" * 20] * 13)))

    def test_underscore_and_punctuation_are_refused(self):
        for bad in ("my_site.test", "a/b.test", "a#b.test", "a?b.test", "a@b.test", "a:b.test"):
            self.assertIsNone(to_hostname(bad), repr(bad))

    def test_leading_or_trailing_hyphen_is_refused(self):
        self.assertIsNone(to_hostname("-shop.test"))
        self.assertIsNone(to_hostname("shop-.test"))

    def test_hebrew_names_still_supported(self):
        self.assertTrue(to_hostname("מצ.com").startswith("xn--"))

    def test_mixed_hebrew_and_digits_still_supported(self):
        self.assertTrue(to_hostname("1112מצ.4").startswith("xn--1112-"))

    def test_standard_names_unchanged(self):
        self.assertEqual(to_hostname("shop.test"), "shop.test")


HOSTS_BEGIN_ONLY = "127.0.0.1 localhost\n" + BEGIN + "\n127.0.0.1 a.test\nuser line after\n"
HOSTS_END_ONLY = "127.0.0.1 localhost\n127.0.0.1 a.test\n" + END + "\nuser line after\n"
HOSTS_TWO_BLOCKS = (
    "127.0.0.1 localhost\n" + BEGIN + "\n127.0.0.1 a.test\n" + END + "\n"
    + BEGIN + "\n127.0.0.1 b.test\n" + END + "\n"
)
HOSTS_END_BEFORE_BEGIN = END + "\n127.0.0.1 x\n" + BEGIN + "\n"


class HostsSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _tmp()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.hosts = self.root / "hosts"
        self.mgr = HostsManager(self.hosts, self.root / "backup")

    def _write(self, text: str):
        self.hosts.write_bytes(text.encode("utf-8"))

    def _bytes(self):
        return self.hosts.read_bytes()

    def test_plain_file_gets_block_and_keeps_user_lines(self):
        self._write("# my comment\n10.0.0.5 intranet\n")
        self.mgr.apply(["shop.test"])
        text = self._bytes().decode("utf-8")
        self.assertIn("# my comment\n10.0.0.5 intranet\n", text)
        self.assertIn("127.0.0.1 shop.test", text)
        self.mgr.remove_block()
        self.assertEqual(self._bytes(), b"# my comment\n10.0.0.5 intranet\n")

    def test_valid_block_is_replaced(self):
        self._write("127.0.0.1 localhost\n" + BEGIN + "\n127.0.0.1 old.test\n" + END + "\n")
        self.mgr.apply(["new.test"])
        text = self._bytes().decode("utf-8")
        self.assertIn("127.0.0.1 new.test", text)
        self.assertNotIn("old.test", text)
        self.assertEqual(text.count(BEGIN), 1)

    def test_begin_without_end_refused_and_file_untouched(self):
        self._write(HOSTS_BEGIN_ONLY)
        before = self._bytes()
        with self.assertRaises(HostsError):
            self.mgr.apply(["x.test"])
        with self.assertRaises(HostsError):
            self.mgr.remove_block()
        self.assertEqual(self._bytes(), before)
        self.assertIn("user line after", self._bytes().decode("utf-8"))

    def test_end_without_begin_refused_and_file_untouched(self):
        self._write(HOSTS_END_ONLY)
        before = self._bytes()
        with self.assertRaises(HostsError):
            self.mgr.apply(["x.test"])
        self.assertEqual(self._bytes(), before)

    def test_two_blocks_refused_and_file_untouched(self):
        self._write(HOSTS_TWO_BLOCKS)
        before = self._bytes()
        with self.assertRaises(HostsError):
            self.mgr.remove_block()
        with self.assertRaises(HostsError):
            self.mgr.apply(["x.test"])
        self.assertEqual(self._bytes(), before)

    def test_end_before_begin_refused(self):
        self._write(HOSTS_END_BEFORE_BEGIN)
        with self.assertRaises(HostsError):
            find_block(HOSTS_END_BEFORE_BEGIN.split("\n"))

    def test_failed_write_leaves_original_intact_and_no_temp_file(self):
        self._write("127.0.0.1 localhost\n10.0.0.5 intranet\n")
        before = self._bytes()
        with mock.patch("core.hosts.os.replace", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                self.mgr.apply(["shop.test"])
        self.assertEqual(self._bytes(), before)
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".")], [])

    def test_failed_write_during_remove_leaves_block_in_place(self):
        self._write("127.0.0.1 localhost\n")
        self.mgr.apply(["shop.test"])
        before = self._bytes()
        with mock.patch("core.hosts.os.replace", side_effect=OSError("disk error")):
            with self.assertRaises(OSError):
                self.mgr.remove_block()
        self.assertEqual(self._bytes(), before)

    def test_backup_of_original_is_kept_and_not_overwritten(self):
        self._write("127.0.0.1 localhost\n")
        self.mgr.apply(["a.test"])
        self.mgr.apply(["b.test"])
        self.assertEqual(self.mgr.backup_path.read_bytes(), b"127.0.0.1 localhost\n")

    def test_backup_never_contains_our_block(self):
        self._write("127.0.0.1 localhost\n" + BEGIN + "\n127.0.0.1 stale.test\n" + END + "\n")
        self.mgr.apply(["a.test"])
        self.assertNotIn(BEGIN.encode(), self.mgr.backup_path.read_bytes())

    def test_restore_backup_brings_back_original(self):
        self._write("127.0.0.1 localhost\n")
        self.mgr.apply(["a.test"])
        self._write("broken")
        self.assertTrue(self.mgr.restore_backup())
        self.assertEqual(self._bytes(), b"127.0.0.1 localhost\n")

    def test_crlf_endings_are_kept(self):
        self.hosts.write_bytes(b"127.0.0.1 localhost\r\n")
        self.mgr.apply(["a.test"])
        self.assertNotIn(b"\n127", self._bytes().replace(b"\r\n", b""))
        self.mgr.remove_block()
        self.assertEqual(self._bytes(), b"127.0.0.1 localhost\r\n")

    def test_permission_error_on_read_is_raised_not_hidden(self):
        with mock.patch("pathlib.Path.read_bytes", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                self.mgr.apply(["a.test"])


class SingletonTests(unittest.TestCase):
    def test_on_this_system_the_first_copy_is_the_only_copy(self):
        s = Singleton()
        self.assertTrue(s.is_first)
        self.assertFalse(s.show_requested())
        s.close()
        s.close()  # safe to call twice

    def test_asking_an_existing_copy_does_not_crash_without_windows(self):
        s = Singleton()
        self.assertIn(s.ask_existing_to_show(), (True, False))
        s.close()

    @unittest.skipUnless(os.name == "nt", "Windows named objects")
    def test_second_copy_detected_and_can_ask_first_to_show(self):
        unique_mutex = f"DummySiteTest-{os.getpid()}-m"
        unique_event = f"DummySiteTest-{os.getpid()}-e"
        with mock.patch.object(singleton_module, "MUTEX_NAME", unique_mutex), \
                mock.patch.object(singleton_module, "EVENT_NAME", unique_event):
            first = Singleton()
            self.addCleanup(first.close)
            second = Singleton()
            self.addCleanup(second.close)
            self.assertTrue(first.is_first)
            self.assertFalse(second.is_first)
            self.assertTrue(second.ask_existing_to_show())
            self.assertTrue(first.show_requested())
            self.assertFalse(first.show_requested())  # auto-reset: one request, one show


if __name__ == "__main__":
    unittest.main()
