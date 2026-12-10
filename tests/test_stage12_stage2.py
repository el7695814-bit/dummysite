"""Stage 2 tests: history, HTTP answers, service lifecycle, connectivity states, certificates."""

import datetime as dt
import http.client
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import NameOID

from core.certs import CertificateManager, thumbprint
from core.connectivity import NetState, internet_reachable
from core.logs import RequestLog
from core.policy import can_start
from core.registry import Registry
from core.server import DummyServer
from core.service import Service, ServiceError
from tests.test_stage2_certs import FakeRunner


def _tmp():
    return tempfile.TemporaryDirectory()


def _get(port, path, host="pages.test", method="GET"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, headers={"Host": host})
    resp = conn.getresponse()
    body = resp.read()
    headers = {k.lower(): v for k, v in resp.getheaders()}
    conn.close()
    return resp.status, headers, body


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _tmp()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "requests.jsonl"

    def test_history_survives_a_restart(self):
        first = RequestLog(self.path)
        first.record("a.test", "/", "served_custom", status=200)
        first.record("b.test", "/x", "not_found", status=404)
        second = RequestLog(self.path)
        domains = [e["domain"] for e in second.recent(10)]
        self.assertEqual(domains, ["b.test", "a.test"])  # newest first

    def test_broken_lines_are_skipped_and_counted(self):
        self.path.write_text('{"domain": "ok.test"}\n{broken json\n\n[1,2]\n{"domain": "ok2.test"}\n',
                             encoding="utf-8")
        log = RequestLog(self.path)
        self.assertEqual([e["domain"] for e in log.recent(10)], ["ok2.test", "ok.test"])
        self.assertEqual(log.bad_lines, 2)

    def test_rotation_keeps_only_the_configured_number_of_files(self):
        log = RequestLog(self.path)
        log.MAX_FILE_BYTES = 300
        for i in range(60):
            log.record("a.test", f"/{i}", "served_custom", status=200, pad="x" * 40)
        names = sorted(p.name for p in self.path.parent.iterdir())
        self.assertIn("requests.1.jsonl", names)
        self.assertNotIn("requests.3.jsonl", names)  # KEEP_FILES = 3: at most .1 and .2 besides the live file

    def test_write_failure_does_not_raise_into_the_server(self):
        self.path.mkdir()  # a directory where the file should be: every write fails
        log = RequestLog(self.path)
        log.record("a.test", "/", "served_custom", status=200)  # must not raise
        self.assertEqual(log.write_errors, 1)
        self.assertEqual(log.recent(1)[0]["domain"], "a.test")  # still kept in memory

    def test_clear_removes_all_files(self):
        log = RequestLog(self.path)
        log.record("a.test", "/", "served_custom", status=200)
        log.clear()
        self.assertFalse(self.path.exists())
        self.assertEqual(log.recent(), [])


class HttpAnswerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _tmp()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.folder = root / "site"
        self.folder.mkdir()
        self.page = self.folder / "index.html"
        self.page.write_text("<html><body><h1>HOME</h1></body></html>", encoding="utf-8")
        (self.folder / "app.js").write_text("window.ok=1", encoding="utf-8")
        self.reg = Registry(root / "d")
        self.reg.add("pages.test", content_source=self.page)
        self.log = RequestLog(root / "log.jsonl")
        self.server = DummyServer(self.reg, self.log, "127.0.0.1", 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.port = self.server.address[1]

    def test_root_returns_the_page(self):
        status, headers, body = _get(self.port, "/")
        self.assertEqual(status, 200)
        self.assertIn(b"HOME", body)

    def test_missing_assets_return_404_not_the_page(self):
        for path in ("/missing.css", "/missing.js", "/logo.png", "/font.woff2", "/doc.pdf"):
            status, _h, body = _get(self.port, path)
            self.assertEqual(status, 404, path)
            self.assertNotIn(b"HOME", body, path)

    def test_unknown_extensionless_path_is_404_by_default(self):
        status, _h, body = _get(self.port, "/about")
        self.assertEqual(status, 404)
        self.assertNotIn(b"HOME", body)

    def test_spa_fallback_serves_the_page_for_routes_but_never_for_missing_scripts(self):
        self.reg.set_spa_fallback("pages.test", True)
        status, _h, body = _get(self.port, "/about")
        self.assertEqual(status, 200)
        self.assertIn(b"HOME", body)
        status, _h, body = _get(self.port, "/missing.js")
        self.assertEqual(status, 404)
        self.assertNotIn(b"HOME", body)

    def test_status_codes_are_logged_as_they_really_were(self):
        _get(self.port, "/missing.css")
        last = self.log.recent(1)[0]
        self.assertEqual(last["status"], 404)
        self.assertEqual(last["result"], "missing_path")

    def test_permission_error_on_read_gives_403(self):
        with mock.patch("pathlib.Path.read_bytes", side_effect=PermissionError("denied")):
            status, _h, _b = _get(self.port, "/")
        self.assertEqual(status, 403)

    def test_other_read_error_gives_500(self):
        with mock.patch("pathlib.Path.read_bytes", side_effect=OSError("disk fault")):
            status, _h, _b = _get(self.port, "/")
        self.assertEqual(status, 500)

    def test_head_request_has_no_body(self):
        status, headers, body = _get(self.port, "/", method="HEAD")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")

    def test_stop_is_idempotent_and_releases_the_port(self):
        self.server.stop()
        self.server.stop()
        with self.assertRaises(OSError):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
            conn.request("GET", "/")
            conn.getresponse()

    def test_stop_before_start_is_safe(self):
        unstarted = DummyServer(self.reg, self.log, "127.0.0.1", 0)
        unstarted.stop()
        unstarted.stop()


class ServiceLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _tmp()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.hosts = self.root / "hosts"
        self.hosts.write_text("127.0.0.1 localhost\n", encoding="utf-8")
        self.svc = Service(data_dir=self.root / "data", hosts_path=self.hosts,
                           http_port=0, https_port=0, runner=FakeRunner())
        self.svc.registry.add("shop.test")

    def tearDown(self):
        self.svc.stop()

    def test_busy_https_port_rolls_back_and_leaves_hosts_untouched(self):
        busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(busy.close)
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        self.svc.https_port = busy.getsockname()[1]
        with self.assertRaises(OSError):
            self.svc.start()
        self.assertFalse(self.svc.running)
        self.assertEqual(self.hosts.read_text(encoding="utf-8"), "127.0.0.1 localhost\n")

    def test_failed_hosts_update_while_running_stops_cleanly(self):
        self.svc.start()
        self.svc.registry.add("other.test")
        with mock.patch.object(self.svc.hosts, "apply", side_effect=OSError("locked")):
            with self.assertRaises(ServiceError):
                self.svc.reapply()
        self.assertFalse(self.svc.running)
        self.assertEqual(self.hosts.read_text(encoding="utf-8"), "127.0.0.1 localhost\n")

    def test_reapply_with_nothing_left_stops_the_service(self):
        self.svc.start()
        self.svc.registry.set_enabled("shop.test", False)
        self.assertEqual(self.svc.reapply(), "stopped")
        self.assertFalse(self.svc.running)

    def test_stop_twice_is_safe(self):
        self.svc.start()
        self.svc.stop()
        self.svc.stop()
        self.assertEqual(self.hosts.read_text(encoding="utf-8"), "127.0.0.1 localhost\n")

    def test_reapply_when_not_running_does_nothing(self):
        self.assertEqual(self.svc.reapply(), "idle")

    def test_changes_apply_while_running_without_restarting_servers(self):
        self.svc.start()
        http_before = self.svc._http
        self.svc.registry.add("second.test")
        self.assertEqual(self.svc.reapply(), "updated")
        self.assertIs(self.svc._http, http_before)
        self.assertIn("second.test", self.hosts.read_text(encoding="utf-8"))


class ConnectivityStateTests(unittest.TestCase):
    def test_three_states_exist(self):
        self.assertEqual({s.name for s in NetState}, {"UNKNOWN", "ONLINE", "OFFLINE"})

    def test_probe_result_is_a_simple_yes_or_no(self):
        self.assertTrue(internet_reachable(probe=lambda h, p: True))
        self.assertFalse(internet_reachable(probe=lambda h, p: False))

    def test_start_refused_while_the_first_check_is_still_running(self):
        d = can_start(is_admin=True, real_internet=False, test_mode=False,
                      has_enabled_domains=True, internet_checked=False)
        self.assertFalse(d.allowed)
        self.assertIn("עדיין מתבצעת", d.reason)

    def test_bypass_allows_start_even_before_the_check(self):
        d = can_start(is_admin=True, real_internet=False, test_mode=True,
                      has_enabled_domains=True, internet_checked=False)
        self.assertTrue(d.allowed)


class StubbornRunner(FakeRunner):
    """Like FakeRunner, but removing a certificate from the store always fails."""

    def __call__(self, args):
        if list(args[:3]) == ["certutil", "-user", "-delstore"]:
            return 1, "access denied"
        return super().__call__(args)


def _write_pem_cert(path, cert):
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


class CertificateValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _tmp()
        self.addCleanup(self.tmp.cleanup)
        self.runner = FakeRunner()
        self.mgr = CertificateManager(Path(self.tmp.name) / "certs", runner=self.runner)
        self.mgr.sync(["a.test"])

    def test_fresh_leaf_is_valid(self):
        self.assertTrue(self.mgr.leaf_is_valid("a.test"))

    def test_leaf_with_wrong_name_is_invalid(self):
        key, cert = self.mgr._leaf_paths("a.test")
        other_key, other_cert = self.mgr._leaf_paths("b.test")
        other_key.write_bytes(key.read_bytes())
        other_cert.write_bytes(cert.read_bytes())  # certificate for a.test, placed under b.test
        self.assertFalse(self.mgr.leaf_is_valid("b.test"))

    def test_leaf_with_mismatched_key_is_invalid(self):
        key, _cert = self.mgr._leaf_paths("a.test")
        from core.certs import _ec_key
        self.mgr._write_key(key, _ec_key())  # a different private key
        self.assertFalse(self.mgr.leaf_is_valid("a.test"))

    def test_expired_leaf_is_invalid_and_sync_reissues_it(self):
        ca_cert = self.mgr._load_cert(self.mgr.ca_cert_path)
        ca_key = self.mgr._load_key(self.mgr.ca_key_path)
        from core.certs import _ec_key
        key = _ec_key()
        past = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)
        expired = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "a.test")]))
            .issuer_name(ca_cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(past - dt.timedelta(days=1))
            .not_valid_after(past)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("a.test")]), critical=False)
            .sign(ca_key, hashes.SHA256())
        )
        key_path, cert_path = self.mgr._leaf_paths("a.test")
        self.mgr._write_key(key_path, key)
        _write_pem_cert(cert_path, expired)
        self.assertFalse(self.mgr.leaf_is_valid("a.test"))
        self.mgr.sync(["a.test"])
        self.assertTrue(self.mgr.leaf_is_valid("a.test"))

    def test_corrupted_ca_is_archived_and_replaced(self):
        old_thumb = thumbprint(self.mgr._load_cert(self.mgr.ca_cert_path))
        self.mgr.ca_cert_path.write_bytes(b"not a certificate")
        self.mgr.ensure_ca()
        archived = list(self.mgr.certs_dir.glob("ca.crt.old-*"))
        self.assertEqual(len(archived), 1)
        self.assertNotEqual(thumbprint(self.mgr._load_cert(self.mgr.ca_cert_path)), old_thumb)
        self.assertTrue(self.mgr.ca_is_valid())

    def test_leaves_signed_by_the_old_ca_are_reissued_after_regeneration(self):
        self.mgr.ca_cert_path.write_bytes(b"broken")
        self.mgr.sync(["a.test"])
        self.assertTrue(self.mgr.leaf_is_valid("a.test"))

    def test_purge_removes_the_archived_ca_from_the_trust_store_too(self):
        self.mgr.install_ca()
        self.mgr.ca_cert_path.write_bytes(b"broken")
        self.mgr.ensure_ca()  # archives the installed CA, creates a new one
        self.mgr.install_ca()
        self.assertEqual(len(self.runner.store), 2)
        self.mgr.purge()
        self.assertEqual(self.runner.store, set())
        self.assertEqual(list(self.mgr.certs_dir.glob("*")), [])

    def test_purge_keeps_keys_when_trust_store_cannot_be_cleaned(self):
        stubborn = StubbornRunner()
        mgr = CertificateManager(self.mgr.certs_dir, runner=stubborn)
        mgr.install_ca()
        from core.certs import CertificateError
        with self.assertRaises(CertificateError):
            mgr.purge()
        self.assertTrue(mgr.ca_key_path.exists())  # kept so the removal can be retried


if __name__ == "__main__":
    unittest.main()
