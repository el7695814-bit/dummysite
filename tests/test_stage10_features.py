import http.client
import tempfile
import unittest
from pathlib import Path

from core.logs import RequestLog
from core.registry import Registry
from core.server import DummyServer, resolve_asset


class AssetResolutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "page"
        self.folder.mkdir()
        (self.folder / "app.js").write_text("console.log(1)", encoding="utf-8")
        (self.folder / "style.css").write_text("body{}", encoding="utf-8")
        (self.folder / "secret.exe").write_bytes(b"MZ")
        (Path(self.tmp.name) / "outside.js").write_text("x", encoding="utf-8")

    def test_sibling_script_is_found(self):
        self.assertEqual(resolve_asset(self.folder, "/app.js"), (self.folder / "app.js").resolve())

    def test_unsupported_extension_is_refused(self):
        self.assertIsNone(resolve_asset(self.folder, "/secret.exe"))

    def test_path_escape_is_refused(self):
        self.assertIsNone(resolve_asset(self.folder, "/../outside.js"))
        self.assertIsNone(resolve_asset(self.folder, "/%2e%2e/outside.js"))

    def test_missing_file_is_refused(self):
        self.assertIsNone(resolve_asset(self.folder, "/nothing.js"))


class ServedAssetTests(unittest.TestCase):
    def test_page_and_its_script_are_both_served_with_their_own_types(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        folder = root / "site"
        folder.mkdir()
        page = folder / "index.html"
        page.write_text("<html><body><script src='app.js'></script></body></html>", encoding="utf-8")
        (folder / "app.js").write_text("window.ok=1", encoding="utf-8")
        reg = Registry(root / "d")
        reg.add("pages.test", content_source=page)
        log = RequestLog(root / "log.jsonl")
        server = DummyServer(reg, log, "127.0.0.1", 0)
        server.start()
        self.addCleanup(server.stop)
        port = server.address[1]

        def get(path):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", path, headers={"Host": "pages.test"})
            resp = conn.getresponse()
            body = resp.read()
            ctype = resp.getheader("Content-Type")
            conn.close()
            return resp.status, ctype, body

        status, ctype, body = get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        status, ctype, body = get("/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", ctype)
        self.assertEqual(body, b"window.ok=1")


if __name__ == "__main__":
    unittest.main()
