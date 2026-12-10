"""Local HTTP and HTTPS server for the dummy domains.

Binds to 127.0.0.1 only. Only listed and enabled domains are answered.

How a request is answered:
- unknown or disabled host ............................ 404
- plain HTTP to an enabled domain ..................... 301 to the HTTPS address
- "/" ................................................ the domain's page
- an existing file in the page's folder (supported format) ... that file
- a path WITH a file extension that does not exist ... 404 (never the page)
- any other path (no extension) ....................... 404, or the page if the
  domain has spa_fallback enabled (off by default)
- read errors: missing file 404, permission denied 403, other read errors 500
- a client that disconnects while the response is being sent is not an error
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

from . import banner
from .logs import RequestLog
from .registry import DEFAULT_TYPE, Registry, content_type_for

EMPTY_PAGE = b"<!doctype html><html><head><meta charset='utf-8'></head><body></body></html>"
ROOT_PATHS = ("", "/")
TEXT = "text/plain; charset=utf-8"


def resolve_asset(source_dir: Path, request_path: str) -> Optional[Path]:
    """A file that a page asks for (script, style, image) from the page's own folder.

    Only supported formats are served, and only from inside source_dir. Anything that
    would escape that folder (for example with ../) is refused.
    """
    from .registry import CONTENT_TYPES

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


def has_extension(request_path: str) -> bool:
    return bool(Path(unquote(request_path or "")).suffix)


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
            self._respond(host, path, 404, b"Not found", TEXT, "not_found", {}, info, head_only)
            return

        if self.redirect_https and not self.is_https:
            name = self.registry.hostname_for(entry) or host
            port = "" if self.https_port == 443 else f":{self.https_port}"
            location = f"https://{name}{port}{self.path}"
            self._respond(host, path, 301, b"", TEXT, "redirect_to_https", {"location": location},
                          info, head_only, headers={"Location": location})
            return

        try:
            status, body, ctype, result, details = self._build(entry, path)
        except PermissionError as exc:
            status, body, ctype, result, details = 403, b"Forbidden", TEXT, "forbidden", {"detail": str(exc)}
        except FileNotFoundError as exc:
            status, body, ctype, result, details = 404, b"Not found", TEXT, "missing_file", {"detail": str(exc)}
        except OSError as exc:
            status, body, ctype, result, details = 500, b"Internal error", TEXT, "read_error", {"detail": str(exc)}
        self._respond(host, path, status, body, ctype, result, details, info, head_only)

    def _build(self, entry, path: str):
        """Return (status, body, content_type, result, log_details) for a request on an enabled domain."""
        show_banner = self.registry.show_banner
        source_file = self._source_file(entry)

        if path not in ROOT_PATHS and source_file is not None:
            asset = resolve_asset(source_file.parent, path)
            if asset is not None:
                ctype = content_type_for(asset.name)
                body = banner.inject(asset.read_bytes(), ctype, enabled=show_banner)
                return 200, body, ctype, "served_asset", {
                    "content_file": str(asset), "source": str(source_file),
                    "banner": show_banner, "content_type": ctype,
                }

        if path in ROOT_PATHS:
            return self._page(entry, fallback=False)

        if has_extension(path) or not getattr(entry, "spa_fallback", False):
            return 404, b"Not found", TEXT, "missing_path", {"detail": "הקובץ או הנתיב לא נמצאו"}

        return self._page(entry, fallback=True)

    def _page(self, entry, fallback: bool):
        content_path, result = self._resolve_content(entry)
        if content_path is None:
            body, ctype, source = EMPTY_PAGE, DEFAULT_TYPE, ""
        else:
            raw = content_path.read_bytes()
            if result == "served_custom":
                ctype, source = entry.content_type, entry.source_path or ""
            else:
                ctype, source = self.registry.default_content_type(), self.registry.default_source() or ""
            body = raw
        show_banner = self.registry.show_banner
        body = banner.inject(body, ctype, enabled=show_banner)
        if fallback:
            result = "served_fallback"
        return 200, body, ctype, result, {
            "content_file": str(content_path) if content_path else "",
            "source": source, "banner": show_banner, "content_type": ctype,
        }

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

    def _respond(self, host, path, status, body, ctype, result, details, info, head_only, headers=None) -> None:
        """Record the real status first, then send, so the history is complete when the client gets the answer."""
        self.log.record(host, path, result, status=status, **details, **info)
        self._send(status, body, ctype, head_only, headers)

    def _send(self, status: int, body: bytes, content_type: str, head_only: bool,
              headers: Optional[dict] = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if not head_only and body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            return  # the browser went away; nothing to do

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
        self._closed = False

    @property
    def address(self) -> tuple[str, int]:
        return self._httpd.server_address[:2]

    def start(self) -> None:
        if self._thread is not None or self._closed:
            return
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop serving and release the port. Safe to call more than once, and before start()."""
        if self._closed:
            return
        self._closed = True
        if self._thread is not None:
            self._httpd.shutdown()
            self._thread.join(timeout=5)
        self._httpd.server_close()
