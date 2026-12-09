"""Inject the 'dummy content' banner into HTML responses at serve time.

The banner is added by the server, never written into the user's file, and it can
be switched off completely. It is a small rounded pill at the bottom of the page
that does not block clicks. Non-HTML content is always returned unchanged.
"""

from __future__ import annotations

import re

BANNER_TEXT = "תוכן דמה"

_BANNER_HTML = (
    '<div id="dummysite-banner" dir="rtl" style="'
    "position:fixed;bottom:16px;left:50%;transform:translateX(-50%);z-index:2147483647;"
    "display:flex;align-items:center;gap:8px;padding:8px 16px;border-radius:999px;"
    "background:rgba(17,24,39,.92);color:#fff;font:600 13px 'Segoe UI',Tahoma,sans-serif;"
    'box-shadow:0 8px 24px rgba(0,0,0,.25);pointer-events:none">'
    '<span style="width:8px;height:8px;border-radius:50%;background:#ef4444;display:inline-block">'
    "</span>"
    f"{BANNER_TEXT}</div>"
)

_BODY_OPEN = re.compile(r"<body\b[^>]*>", re.IGNORECASE)


def is_html(content_type: str) -> bool:
    return content_type.split(";")[0].strip().lower() == "text/html"


def inject(body: bytes, content_type: str, enabled: bool = True) -> bytes:
    """Return the body with the banner added, when enabled and the content is HTML."""
    if not enabled or not is_html(content_type):
        return body
    text = body.decode("utf-8", errors="replace")
    match = _BODY_OPEN.search(text)
    if match:
        pos = match.end()
        text = text[:pos] + _BANNER_HTML + text[pos:]
    else:
        text = _BANNER_HTML + text
    return text.encode("utf-8")
