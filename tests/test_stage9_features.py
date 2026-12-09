import http.client
import tempfile
import unittest
from pathlib import Path

from core.logs import RequestLog
from core.registry import Registry, RegistryError, to_hostname
from core.server import DummyServer


class HostnameTests(unittest.TestCase):
    def test_standard_names_unchanged(self):
        self.assertEqual(to_hostname("shop.test"), "shop.test")

    def test_hebrew_and_mixed_names_get_a_system_form(self):
        self.assertTrue(to_hostname("מצ.com").startswith("xn--"))
        self.assertTrue(to_hostname("1112מצ.4").startswith("xn--1112-"))

    def test_names_that_cannot_be_used_return_none(self):
        self.assertIsNone(to_hostname("bad name"))
        self.assertIsNone(to_hostname("a..b"))


class RegistryNewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.reg = Registry(Path(self.tmp.name) / "d")

    def test_non_standard_name_is_kept_marked_and_runnable(self):
        entry = self.reg.add("1112מצ.4", strict=False)
        self.assertFalse(entry.valid)
        self.assertIsNotNone(self.reg.hostname_for(entry))
        self.assertIn(self.reg.hostname_for(entry), self.reg.enabled_hostnames())
        self.assertEqual(self.reg.unusable_enabled(), [])

    def test_resolve_by_typed_or_system_name(self):
        entry = self.reg.add("1112מצ.4", strict=False)
        system = self.reg.hostname_for(entry)
        self.assertEqual(self.reg.resolve_host(system).domain, "1112מצ.4")
        self.assertEqual(self.reg.resolve_host("1112מצ.4").domain, "1112מצ.4")

    def test_unusable_name_is_listed_not_started(self):
        self.reg.add("bad name", strict=False)
        self.assertEqual(self.reg.enabled_hostnames(), [])
        self.assertEqual(self.reg.unusable_enabled(), ["bad name"])

    def test_rename_moves_the_content_file(self):
        src = Path(self.tmp.name) / "p.html"
        src.write_text("<html></html>", encoding="utf-8")
        self.reg.add("old.test", content_source=src)
        self.reg.rename("old.test", "new.test")
        self.assertIsNone(self.reg.get("old.test"))
        self.assertTrue((self.reg.content_dir / "new.test.html").is_file())
        self.assertFalse((self.reg.content_dir / "old.test.html").exists())

    def test_rename_to_existing_name_refused(self):
        self.reg.add("a.test")
        self.reg.add("b.test")
        with self.assertRaises(RegistryError):
            self.reg.rename("a.test", "b.test")


class LogDetailTests(unittest.TestCase):
    def test_details_are_stored_and_returned(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        log = RequestLog(Path(tmp.name) / "log.jsonl")
        log.record("shop.test", "/", "served_custom", status=200, scheme="https",
                   source="C:/pages/shop.html", banner=True)
        last = log.recent(1)[0]
        self.assertEqual(last["source"], "C:/pages/shop.html")
        self.assertEqual(last["status"], 200)
        self.assertTrue(last["banner"])


class HttpRedirectTests(unittest.TestCase):
    def test_plain_http_request_is_redirected_to_https(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        reg = Registry(root / "d")
        reg.add("shop.test")
        log = RequestLog(root / "log.jsonl")
        server = DummyServer(reg, log, "127.0.0.1", 0, redirect_https=True, https_port=443)
        server.start()
        self.addCleanup(server.stop)
        port = server.address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/page?x=1", headers={"Host": "shop.test"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 301)
        self.assertEqual(resp.getheader("Location"), "https://shop.test/page?x=1")
        self.assertEqual(log.recent(1)[0]["result"], "redirect_to_https")


if __name__ == "__main__":
    unittest.main()
