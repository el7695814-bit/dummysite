"""Request history: what was requested, when, from where, and what was returned.

- Existing history is loaded at start-up, so it survives a restart. Broken lines are skipped
  and counted; one bad line never stops the program.
- The file is rotated when it reaches MAX_FILE_BYTES. Only KEEP_FILES files are kept.
- A failed write is counted in write_errors and never raised to the server.
"""

from __future__ import annotations

import json
import os
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Deque


class RequestLog:
    MAX_FILE_BYTES = 5 * 1024 * 1024
    KEEP_FILES = 3

    def __init__(self, log_path: Path, max_memory: int = 500):
        self.log_path = Path(log_path)
        self._lock = threading.Lock()
        self._recent: Deque[dict] = deque(maxlen=max_memory)
        self.bad_lines = 0
        self.write_errors = 0
        self._load()

    # ----- files -------------------------------------------------------
    def _rotated(self, index: int) -> Path:
        return self.log_path.with_name(f"{self.log_path.stem}.{index}{self.log_path.suffix}")

    def _files_oldest_first(self) -> list[Path]:
        paths = [self._rotated(i) for i in range(self.KEEP_FILES - 1, 0, -1)] + [self.log_path]
        return [p for p in paths if p.is_file()]

    def _load(self) -> None:
        for path in self._files_oldest_first():
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                self.bad_lines += 1
                continue
            for line in lines:
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    self.bad_lines += 1
                    continue
                if isinstance(entry, dict):
                    self._recent.append(entry)
                else:
                    self.bad_lines += 1

    def _rotate_if_needed(self) -> None:
        try:
            if not self.log_path.exists() or self.log_path.stat().st_size < self.MAX_FILE_BYTES:
                return
        except OSError:
            return
        self._rotated(self.KEEP_FILES - 1).unlink(missing_ok=True)
        for i in range(self.KEEP_FILES - 2, 0, -1):
            source = self._rotated(i)
            if source.exists():
                os.replace(source, self._rotated(i + 1))
        os.replace(self.log_path, self._rotated(1))

    # ----- public API --------------------------------------------------
    def record(self, domain: str, path: str, result: str, note=None, **details) -> None:
        """result examples: served_custom, served_default, served_asset, not_found, missing_path,
        forbidden, read_error, redirect_to_https. details may include status, scheme, client,
        user_agent, content_type, content_file, source, banner, location, detail."""
        entry = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "domain": domain,
            "path": path,
            "result": result,
            "note": note or "",
            **details,
        }
        with self._lock:
            self._recent.append(entry)
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                self._rotate_if_needed()
                with self.log_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError:
                self.write_errors += 1

    def recent(self, limit: int = 100) -> list[dict]:
        with self._lock:
            return list(self._recent)[-limit:][::-1]

    def clear(self) -> None:
        with self._lock:
            self._recent.clear()
            for path in [self.log_path] + [self._rotated(i) for i in range(1, self.KEEP_FILES)]:
                path.unlink(missing_ok=True)
