"""Local HTTP and HTTPS server for the dummy domains.

Binds to 127.0.0.1 only. Only domains listed and enabled are answered; any other
host name gets 404. On the plain HTTP port, an enabled domain is redirected to its
HTTPS address, so the browser shows the secure connection.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from urllib.parse import unquote

from . import banner
from .logs import RequestLog
from .registry import CONTENT_TYPES, DEFAULT_TYPE, Registry, content_type_for

EMPTY_PAGE = b"<!doctype html><html><head><meta charset='utf-8'></head><body></body></html>"


def resolve_asset(source_dir: Path, request_path: str) -> Optional[Path]:
    """A file that a page asks for (script, style, image) from the page's own folder.

    Only supported formats are served, and only from inside source_dir. Anything that
    would escape that folder (for example with ../) is refused.
    """
    relative = unquote(request_path or "").lstrip("/")
    if not relative:
        return None
    base = source_dir.resolve()
    candidate = (base / relative).resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    if candidate.is_file() and candidate.suffix.lower() in CONTENT_TYPES:
        return candidate
    return None


class DummyHandler(BaseHTTPRequestHandler):
    # Set by the server factory below.
    registry: Registry
    log: RequestLog
    is_https: bool = False
    redirect_https: bool = False
    https_port: int = 443

    server_version = "DummySite"

    def do_GET(self):  # noqa: N802 (name required by http.server)
        self._handle()

    def do_HEAD(self):  # noqa: N802
        self._handle(head_only=True)

    def _host(self) -> str:
        raw = self.headers.get("Host", "") or ""
        return raw.split(":")[0].strip().lower().rstrip(".")

    def _info(self) -> dict:
        return {
            "scheme": "https" if self.is_https else "http",
            "client": self.client_address[0],
            "user_agent": self.headers.get("User-Agent", ""),
        }

    def _handle(self, head_only: bool = False) -> None:
        host = self._host()
        path = self.path.split("?")[0]
        info = self._info()
        entry = self.registry.resolve_host(host)

        if entry is None or not entry.enabled:
            self.log.record(host, path, "not_found", status=404, **info)
            self._send(404, b"Not found", "text/plain; charset=utf-8", head_only)
            return

        if self.redirect_https and not self.is_https:
            name = self.registry.hostname_for(entry) or host
            port = "" if self.https_port == 443 else f":{self.https_port}"
            location = f"https://{name}{port}{self.path}"
            self.log.record(host, path, "redirect_to_https", status=301, location=location, **info)
            self._send(301, b"", "text/plain; charset=utf-8", head_only, {"Location": location})
            return

        source_file = self._source_file(entry)
        if source_file is not None and path not in ("", "/"):
            asset = resolve_asset(source_file.parent, path)
            if asset is not None:
                body = asset.read_bytes()
                content_type = content_type_for(asset.name)
                show_banner = self.registry.show_banner
                body = banner.inject(body, content_type, enabled=show_banner)
                self.log.record(host, path, "served_asset", status=200, content_type=content_type,
                                content_file=str(asset), source=str(source_file), banner=show_banner, **info)
                self._send(200, body, content_type, head_only)
                return

        content_path, result = self._resolve_content(entry)
        if content_path is None:
            body = EMPTY_PAGE
            content_type = DEFAULT_TYPE
            source = ""
        else:
            body = content_path.read_bytes()
            if result == "served_custom":
                content_type = entry.content_type
                source = entry.source_path or ""
            else:
                content_type = self.registry.default_content_type()
                source = self.registry.default_source() or ""

        show_banner = self.registry.show_banner
        body = banner.inject(body, content_type, enabled=show_banner)
        self.log.record(
            host, path, result, status=200, content_type=content_type,
            content_file=str(content_path) if content_path else "", source=source,
            banner=show_banner, **info,
        )
        self._send(200, body, content_type, head_only)

    def _source_file(self, entry) -> Optional[Path]:
        """The original page file for this entry, so its folder can supply sibling files."""
        if entry.content_file:
            if entry.source_path and Path(entry.source_path).is_file():
                return Path(entry.source_path)
            return None
        source = self.registry.default_source()
        if source and Path(source).is_file():
            return Path(source)
        return None

    def _resolve_content(self, entry) -> tuple[Optional[Path], str]:
        if entry.content_file:
            path = self.registry.content_dir / entry.content_file
            if path.is_file():
                return path, "served_custom"
        default = self.registry.default_path()
        if default is not None:
            return default, "served_default"
        return None, "served_empty"

    def _send(self, status: int, body: bytes, content_type: str, head_only: bool,
              headers: Optional[dict] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if not head_only and body:
            self.wfile.write(body)

    def log_message(self, format, *args):  # silence default stderr logging
        return


class DummyServer:
    def __init__(self, registry: Registry, log: RequestLog, host: str = "127.0.0.1", port: int = 80,
                 ssl_context=None, redirect_https: bool = False, https_port: int = 443):
        attrs = {
            "registry": registry,
            "log": log,
            "is_https": ssl_context is not None,
            "redirect_https": redirect_https,
            "https_port": https_port,
        }
        handler = type("BoundHandler", (DummyHandler,), attrs)
        self._httpd = ThreadingHTTPServer((host, port), handler)
        if ssl_context is not None:
            # Wrap the listening socket; each connection gets TLS with the SNI-selected certificate.
            self._httpd.socket = ssl_context.wrap_socket(self._httpd.socket, server_side=True)
        self._thread: Optional[threading.Thread] = None

    @property
    def address(self) -> tuple[str, int]:
        return self._httpd.server_address[:2]

    def start(self) -> None:
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread:
            self._thread.join(timeout=5)
