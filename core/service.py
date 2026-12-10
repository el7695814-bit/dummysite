"""Service controller: ties registry, certificates, hosts file, and servers together.

start():   validates and syncs certificates, creates both servers, starts them, then writes
           the hosts block. Any failure rolls back everything that was already started.
reapply(): applies changes made while running. Certificates and hosts are updated; if that
           fails, the service is stopped so that no half-applied state is left behind.
stop():    stops both servers, removes the hosts block, flushes DNS. Each step is attempted
           even if an earlier one fails; the error is kept in last_error.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .certs import CertificateManager, Runner, _default_runner
from .hosts import HostsManager, default_hosts_path
from .logs import RequestLog
from .registry import Registry
from .server import DummyServer


class ServiceError(RuntimeError):
    pass


class Service:
    def __init__(
        self,
        data_dir: Path,
        hosts_path: Optional[Path] = None,
        http_port: int = 80,
        https_port: int = 443,
        bind_host: str = "127.0.0.1",
        runner: Runner = _default_runner,
    ):
        self.data_dir = Path(data_dir)
        self.registry = Registry(self.data_dir)
        self.certs = CertificateManager(self.data_dir / "certs", runner=runner)
        self.hosts = HostsManager(hosts_path or default_hosts_path(), self.data_dir / "backup")
        self.log = RequestLog(self.data_dir / "requests.jsonl")
        self.http_port = http_port
        self.https_port = https_port
        self.bind_host = bind_host
        self.skipped_domains: list[str] = []
        self.last_error: Optional[str] = None
        self._runner = runner
        self._http: Optional[DummyServer] = None
        self._https: Optional[DummyServer] = None

    @property
    def running(self) -> bool:
        return self._http is not None

    def start(self) -> None:
        if self.running:
            raise ServiceError("השירות כבר פועל")
        names = self.registry.enabled_hostnames()
        self.skipped_domains = self.registry.unusable_enabled()
        self.last_error = None
        if not names:
            raise ServiceError("אין דומיינים פעילים להפעלה")

        self.certs.sync(names)
        ssl_ctx = self.certs.build_ssl_context()

        http = DummyServer(self.registry, self.log, self.bind_host, self.http_port,
                           redirect_https=True, https_port=self.https_port)
        try:
            https = DummyServer(self.registry, self.log, self.bind_host, self.https_port,
                                ssl_context=ssl_ctx, https_port=self.https_port)
        except OSError:
            http.stop()  # releases the port that was already bound
            raise
        try:
            http.start()
            https.start()
        except BaseException:
            http.stop()
            https.stop()
            raise
        self._http, self._https = http, https

        try:
            self.hosts.apply(names)
        except OSError:
            self.stop()
            raise
        self.flush_dns()

    def reapply(self) -> str:
        """Bring certificates and hosts in line with the list. Returns 'idle', 'updated' or 'stopped'."""
        if not self.running:
            return "idle"
        names = self.registry.enabled_hostnames()
        self.skipped_domains = self.registry.unusable_enabled()
        if not names:
            self.stop()
            return "stopped"
        try:
            self.certs.sync(names)
            self.hosts.apply(names)
        except Exception as exc:  # noqa: BLE001 - any failure must leave a clean state
            self.stop()
            raise ServiceError(
                f"עדכון השירות נכשל, והשירות נעצר כדי למנוע מצב חלקי: {exc}"
            ) from exc
        self.flush_dns()
        return "updated"

    def stop(self) -> None:
        """Stop everything. Each step is attempted even if an earlier one fails."""
        for server in (self._http, self._https):
            if server is not None:
                try:
                    server.stop()
                except Exception as exc:  # noqa: BLE001 - keep cleaning up the rest
                    self.last_error = f"עצירת שרת נכשלה: {exc}"
        self._http = self._https = None
        try:
            self.hosts.remove_block()
        except OSError as exc:
            self.last_error = f"הסרת הבלוק מקובץ ה-hosts נכשלה: {exc}"
        self.flush_dns()

    def flush_dns(self) -> None:
        """Browsers cache name lookups; flushing makes hosts changes take effect at once."""
        try:
            self._runner(["ipconfig", "/flushdns"])
        except OSError:
            pass  # not fatal: the change still applies once the cache expires

    def ports(self) -> tuple[int, int]:
        """Actual bound ports, useful when ports 0 were requested in tests."""
        if not self.running:
            raise ServiceError("השירות אינו פועל")
        return self._http.address[1], self._https.address[1]

    def purge(self) -> None:
        """Complete removal of everything this program changed, except the user's data files."""
        if self.running:
            self.stop()
        self.hosts.remove_block()
        self.certs.purge()
        self.log.clear()
