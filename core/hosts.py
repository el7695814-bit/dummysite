"""Manage only our own block inside the hosts file. Strict checks and safe writes.

Rules:
- Only the lines between our BEGIN and END markers are ever changed.
- A file whose markers are broken (BEGIN without END, END without BEGIN, END before BEGIN,
  or more than one block) is never modified. The operation fails with a clear error.
- Writes go to a temporary file in the same folder, are flushed to disk, and then replace
  the original with os.replace. A failed write leaves the original untouched.
- The first time the file is changed, a backup of the original is kept. The backup is
  never overwritten.
- Line endings (CRLF or LF) of the file are kept.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Iterable, Optional

BEGIN = "# >>> DummySite BEGIN (do not edit inside this block)"
END = "# <<< DummySite END"
LOCAL_IP = "127.0.0.1"


class HostsError(OSError):
    """The hosts file cannot be changed safely (broken markers, failed write, and so on)."""


def default_hosts_path() -> Path:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return Path(root) / "System32" / "drivers" / "etc" / "hosts"


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def find_block(lines: list[str]) -> Optional[tuple[int, int]]:
    """Return (begin_index, end_index) of our block, None if there is none, or raise HostsError."""
    begins = [i for i, line in enumerate(lines) if line.strip() == BEGIN]
    ends = [i for i, line in enumerate(lines) if line.strip() == END]
    if not begins and not ends:
        return None
    if begins and not ends:
        raise HostsError("בקובץ ה-hosts יש סימון התחלה של DummySite בלי סימון סיום. לא בוצע שינוי.")
    if ends and not begins:
        raise HostsError("בקובץ ה-hosts יש סימון סיום של DummySite בלי סימון התחלה. לא בוצע שינוי.")
    if len(begins) > 1 or len(ends) > 1:
        raise HostsError("נמצאו כמה מקטעי DummySite בקובץ ה-hosts. לא בוצע שינוי.")
    if ends[0] < begins[0]:
        raise HostsError("סימון הסיום של DummySite מופיע לפני סימון ההתחלה. לא בוצע שינוי.")
    return begins[0], ends[0]


def _without(lines: list[str], span: Optional[tuple[int, int]]) -> list[str]:
    if span is None:
        return list(lines)
    begin, end = span
    return lines[:begin] + lines[end + 1:]


class HostsManager:
    def __init__(self, hosts_path: Path, backup_dir: Path):
        self.hosts_path = Path(hosts_path)
        self.backup_dir = Path(backup_dir)
        self.backup_path = self.backup_dir / "hosts.backup"

    # ----- reading and writing -----------------------------------------
    def _read(self) -> tuple[bytes, list[str], str]:
        raw = self.hosts_path.read_bytes()
        text = raw.decode("utf-8", errors="surrogateescape")
        eol = "\r\n" if b"\r\n" in raw else "\n"
        lines = text.replace("\r\n", "\n").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        return raw, lines, eol

    def _write(self, lines: list[str], eol: str) -> None:
        data = (eol.join(lines) + eol).encode("utf-8", errors="surrogateescape")
        _atomic_write_bytes(self.hosts_path, data)

    def _ensure_backup(self, raw: bytes, kept_text: Optional[bytes], span) -> None:
        """Keep one backup of the original. It is written only if no backup exists yet."""
        if self.backup_path.exists():
            return
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(self.backup_path, raw if span is None else (kept_text or b""))

    # ----- public API --------------------------------------------------
    def managed_domains(self) -> list[str]:
        """Return the domains currently listed in our block."""
        _raw, lines, _eol = self._read()
        span = find_block(lines)
        if span is None:
            return []
        begin, end = span
        result = []
        for line in lines[begin + 1:end]:
            parts = line.split()
            if len(parts) >= 2:
                result.append(parts[1])
        return result

    def apply(self, domains: Iterable[str]) -> None:
        """Replace our block with exactly the given domains. Other lines are kept as they are."""
        raw, lines, eol = self._read()
        span = find_block(lines)  # raises HostsError before anything is written
        kept = _without(lines, span)
        kept_bytes = (eol.join(kept) + eol).encode("utf-8", errors="surrogateescape")
        self._ensure_backup(raw, kept_bytes, span)
        block = [BEGIN] + [f"{LOCAL_IP} {d}" for d in sorted(set(domains))] + [END]
        self._write(kept + block, eol)

    def remove_block(self) -> None:
        """Remove our block. Other lines stay as they were. Refuses a file with broken markers."""
        if not self.hosts_path.exists():
            return
        _raw, lines, eol = self._read()
        span = find_block(lines)
        if span is None:
            return
        self._write(_without(lines, span), eol)

    def restore_backup(self) -> bool:
        """Restore the original hosts file from the backup, using a safe write."""
        if not self.backup_path.exists():
            return False
        _atomic_write_bytes(self.hosts_path, self.backup_path.read_bytes())
        return True

    def has_block(self) -> bool:
        _raw, lines, _eol = self._read()
        return any(line.strip() in (BEGIN, END) for line in lines)
