"""Domain registry: the list of dummy domains, their content, settings, and import/export.

Storage layout (under the data directory):
    config.json                 -> {"default_source", "show_banner", "settings", "domains"}
    content/<domain>.<ext>      -> copies of content files, one per domain
    content/default.<ext>       -> default page in any supported format (optional)

Safety rules (stage 1):
- A file is never removed before its replacement is ready. Old files are moved aside,
  and deleted only after the configuration is saved successfully.
- If saving the configuration fails, the previous files and entry are restored.
- Configuration is written atomically (temporary file, fsync, os.replace).

Validity has two levels:
- valid: the name follows the standard domain format (shown in normal colour);
- runnable: the name can be turned into a system hostname (IDNA, with a punycode fallback
  per label). Only runnable names are started.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Optional

_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)

CONTENT_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
}
DEFAULT_TYPE = "text/html; charset=utf-8"
MAX_NAME_LENGTH = 253
MAX_LABEL_LENGTH = 63


class RegistryError(ValueError):
    """Raised for invalid input (bad domain name, missing file, unsupported format, and so on)."""


def content_type_for(name: str) -> str:
    return CONTENT_TYPES.get(Path(name).suffix.lower(), "application/octet-stream")


def clean_domain(name: str) -> str:
    return (name or "").strip().lower().rstrip(".")


def is_valid_domain(name: str) -> bool:
    return bool(_DOMAIN_RE.match(name or ""))


def name_problem(name: str) -> Optional[str]:
    """Why a name cannot be used at all, or None if it is acceptable.

    Letters and digits of any script are allowed (so Hebrew names work). Control characters,
    whitespace, NUL and punctuation other than '-' and '.' are refused.
    """
    if not name:
        return "השם ריק"
    if "\x00" in name:
        return "השם מכיל תו NUL"
    for ch in name:
        code = ord(ch)
        if code < 32 or code == 127:
            return "השם מכיל תו בקרה"
        if ch.isspace():
            return "השם מכיל רווח"
        if not (ch.isalnum() or ch in "-."):
            return f"תו לא חוקי בשם: {ch}"
    if len(name) > MAX_NAME_LENGTH:
        return "השם ארוך מדי"
    for label in name.split("."):
        if not label:
            return "השם מכיל תווית ריקה"
        if len(label) > MAX_LABEL_LENGTH:
            return "אחת התוויות ארוכה מדי"
        if label.startswith("-") or label.endswith("-"):
            return "תווית לא יכולה להתחיל או להסתיים במקף"
    return None


def _ascii_hostname_ok(host: str) -> bool:
    if not host or len(host) > MAX_NAME_LENGTH:
        return False
    for label in host.split("."):
        if not label or len(label) > MAX_LABEL_LENGTH:
            return False
        if label.startswith("-") or label.endswith("-"):
            return False
        if not all(c.isascii() and (c.isalnum() or c == "-") for c in label):
            return False
    return True


def to_hostname(name: str) -> Optional[str]:
    """System hostname for a name, or None if the name cannot be used at all.

    Standard IDNA is tried first. A label that IDNA refuses (for example Hebrew letters
    mixed with digits) is converted label by label with punycode.
    """
    if name_problem(name) is not None:
        return None
    try:
        host = name.encode("idna").decode("ascii").lower()
        if _ascii_hostname_ok(host):
            return host
    except UnicodeError:
        pass
    parts = []
    for label in name.split("."):
        if label.isascii():
            parts.append(label.lower())
            continue
        try:
            parts.append("xn--" + label.encode("punycode").decode("ascii").lower())
        except UnicodeError:
            return None
    host = ".".join(parts)
    return host if _ascii_hostname_ok(host) else None


def normalize_domain(name: str) -> str:
    """Strict form (used by the command line): raises for an invalid name."""
    value = clean_domain(name)
    if not is_valid_domain(value):
        raise RegistryError(f"שם דומיין לא תקין: {name!r}")
    return value


def _file_stem(domain: str) -> str:
    stem = to_hostname(domain) or domain
    return re.sub(r"[^a-z0-9.\-]", "_", stem) or "site"


def _check_format(path: Path) -> str:
    ext = path.suffix.lower()
    if ext not in CONTENT_TYPES:
        raise RegistryError(f"סוג קובץ לא נתמך: {ext or 'ללא סיומת'}")
    return ext


def _temp_name(tag: str) -> str:
    return f".{tag}-{uuid.uuid4().hex}.tmp"


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(_temp_name(path.stem))
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


@dataclass
class DomainEntry:
    domain: str
    enabled: bool = True
    content_file: Optional[str] = None
    content_type: str = DEFAULT_TYPE
    source_path: Optional[str] = None
    valid: bool = True
    spa_fallback: bool = False  # serve the page for extension-less unknown paths (off by default)


class Registry:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.content_dir = self.data_dir / "content"
        self.config_path = self.data_dir / "config.json"
        self.content_dir.mkdir(parents=True, exist_ok=True)
        self._domains: dict[str, DomainEntry] = {}
        self._default_source: Optional[str] = None
        self._show_banner = True
        self._settings: dict = {}
        self.load()

    # ----- persistence -------------------------------------------------
    def load(self) -> None:
        self._domains = {}
        self._default_source = None
        self._show_banner = True
        self._settings = {}
        if not self.config_path.exists():
            return
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        known = {f.name for f in fields(DomainEntry)}
        for d in raw.get("domains", []):
            entry = DomainEntry(**{k: v for k, v in d.items() if k in known})
            self._domains[entry.domain] = entry
        self._default_source = raw.get("default_source")
        self._show_banner = bool(raw.get("show_banner", True))
        self._settings = dict(raw.get("settings", {}))

    def save(self) -> None:
        payload = {
            "default_source": self._default_source,
            "show_banner": self._show_banner,
            "settings": self._settings,
            "domains": [asdict(e) for e in self.all()],
        }
        _atomic_write_text(self.config_path, json.dumps(payload, ensure_ascii=False, indent=2))

    # ----- transaction helpers -----------------------------------------
    def _stage_copy(self, src: Path) -> Path:
        """Copy src to a temporary file in the content folder and verify the copy."""
        temp = self.content_dir / _temp_name("incoming")
        try:
            shutil.copyfile(src, temp)
            if temp.stat().st_size != src.stat().st_size:
                raise RegistryError("ההעתקה לא הושלמה, הקובץ לא נשמר")
            with open(temp, "r+b") as f:
                os.fsync(f.fileno())
        except RegistryError:
            temp.unlink(missing_ok=True)
            raise
        except OSError as exc:
            temp.unlink(missing_ok=True)
            raise RegistryError(f"העתקת הקובץ נכשלה: {exc}") from exc
        return temp

    def _move_aside(self, displaced: list[Path]) -> list[tuple[Path, Path]]:
        """Move existing files out of the way, keeping them as backups (not deleted yet)."""
        moved: list[tuple[Path, Path]] = []
        try:
            for old in displaced:
                if old.exists():
                    backup = self.content_dir / _temp_name("previous")
                    os.replace(old, backup)
                    moved.append((old, backup))
        except BaseException:
            self._restore(None, moved)
            raise
        return moved

    def _swap_in(self, temp: Path, dest: Path, displaced: list[Path]) -> list[tuple[Path, Path]]:
        """Put the new file in place. The old files stay available as backups until commit."""
        try:
            moved = self._move_aside(displaced)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
        try:
            os.replace(temp, dest)
        except BaseException:
            temp.unlink(missing_ok=True)
            self._restore(None, moved)
            raise
        return moved

    def _restore(self, dest: Optional[Path], moved: list[tuple[Path, Path]]) -> None:
        if dest is not None:
            dest.unlink(missing_ok=True)
        for original, backup in reversed(moved):
            if backup.exists():
                os.replace(backup, original)

    @staticmethod
    def _discard(moved: list[tuple[Path, Path]]) -> None:
        for _original, backup in moved:
            backup.unlink(missing_ok=True)

    @staticmethod
    def _restore_entry(entry: DomainEntry, before: DomainEntry) -> None:
        for f in fields(DomainEntry):
            setattr(entry, f.name, getattr(before, f.name))

    def _content_name(self, domain: str, ext: str, owner: Optional[DomainEntry]) -> str:
        """A file name for this domain that does not collide with another domain's file."""
        stem = _file_stem(domain)
        taken = {e.content_file for e in self._domains.values() if e is not owner and e.content_file}
        name = f"{stem}{ext}"
        owns_it = owner is not None and owner.content_file == name
        if name in taken or ((self.content_dir / name).exists() and not owns_it):
            name = f"{stem}-{uuid.uuid4().hex[:8]}{ext}"
        return name

    # ----- settings ----------------------------------------------------
    def get_setting(self, key: str, default=None):
        return self._settings.get(key, default)

    def set_setting(self, key: str, value) -> None:
        self._settings[key] = value
        self.save()

    @property
    def show_banner(self) -> bool:
        return self._show_banner

    def set_show_banner(self, value: bool) -> None:
        self._show_banner = bool(value)
        self.save()

    # ----- queries -----------------------------------------------------
    def all(self) -> list[DomainEntry]:
        return sorted(self._domains.values(), key=lambda e: e.domain)

    def get(self, domain: str) -> Optional[DomainEntry]:
        return self._domains.get(clean_domain(domain))

    def hostname_for(self, entry: DomainEntry) -> Optional[str]:
        return to_hostname(entry.domain)

    def resolve_host(self, host: str) -> Optional[DomainEntry]:
        """Find the entry for a Host header or SNI name, in either the typed or the system form."""
        wanted = (host or "").lower().rstrip(".")
        for entry in self.all():
            if entry.domain == wanted or self.hostname_for(entry) == wanted:
                return entry
        return None

    def enabled_hostnames(self) -> list[str]:
        names = {self.hostname_for(e) for e in self.all() if e.enabled}
        return sorted(n for n in names if n)

    def unusable_enabled(self) -> list[str]:
        return [e.domain for e in self.all() if e.enabled and not self.hostname_for(e)]

    def enabled_domains(self, valid_only: bool = False) -> list[str]:
        return [e.domain for e in self.all() if e.enabled and (e.valid or not valid_only)]

    # ----- mutations ---------------------------------------------------
    def add(self, domain: str, content_source: Optional[Path] = None, strict: bool = True) -> DomainEntry:
        """strict=False keeps a non-standard name as a marked entry instead of refusing it.

        Transactional: if any step fails, the entry is not kept in memory and no file is left behind.
        """
        if strict:
            name, valid = normalize_domain(domain), True
        else:
            name = clean_domain(domain)
            if not name:
                raise RegistryError("שם הדומיין ריק")
            valid = is_valid_domain(name)
        if name in self._domains:
            raise RegistryError(f"הדומיין {name} כבר קיים ברשימה")

        entry = DomainEntry(domain=name, valid=valid)
        dest: Optional[Path] = None
        moved: list[tuple[Path, Path]] = []
        if content_source is not None:
            src = Path(content_source)
            if not src.is_file():
                raise RegistryError("קובץ התוכן לא נמצא")
            ext = _check_format(src)
            temp = self._stage_copy(src)
            dest_name = self._content_name(name, ext, None)
            dest = self.content_dir / dest_name
            moved = self._swap_in(temp, dest, [])
            entry.content_file = dest_name
            entry.source_path = str(src.resolve())
            entry.content_type = content_type_for(dest_name)

        self._domains[name] = entry
        try:
            self.save()
        except BaseException:
            self._domains.pop(name, None)
            self._restore(dest, moved)
            raise
        self._discard(moved)
        return entry

    def rename(self, old: str, new: str) -> DomainEntry:
        entry = self._require(old)
        new_name = clean_domain(new)
        if not new_name:
            raise RegistryError("שם הדומיין ריק")
        if new_name != entry.domain and new_name in self._domains:
            raise RegistryError(f"הדומיין {new_name} כבר קיים ברשימה")

        before = replace(entry)
        old_key = entry.domain
        moved_file: Optional[tuple[Path, Path]] = None
        if entry.content_file:
            old_path = self.content_dir / entry.content_file
            target_name = self._content_name(new_name, Path(entry.content_file).suffix, entry)
            if target_name != entry.content_file and old_path.exists():
                target = self.content_dir / target_name
                try:
                    os.replace(old_path, target)
                except OSError as exc:
                    raise RegistryError(f"שינוי שם קובץ התוכן נכשל: {exc}") from exc
                moved_file = (old_path, target)
                entry.content_file = target_name

        del self._domains[old_key]
        entry.domain = new_name
        entry.valid = is_valid_domain(new_name)
        self._domains[new_name] = entry
        try:
            self.save()
        except BaseException:
            self._domains.pop(new_name, None)
            self._domains[old_key] = entry
            self._restore_entry(entry, before)
            if moved_file is not None and moved_file[1].exists():
                os.replace(moved_file[1], moved_file[0])
            raise
        return entry

    def remove(self, domain: str) -> None:
        name = clean_domain(domain)
        entry = self._domains.get(name)
        if entry is None:
            raise RegistryError(f"הדומיין {name} לא נמצא")
        moved = self._move_aside([self.content_dir / entry.content_file] if entry.content_file else [])
        del self._domains[name]
        try:
            self.save()
        except BaseException:
            self._domains[name] = entry
            self._restore(None, moved)
            raise
        self._discard(moved)

    def set_spa_fallback(self, domain: str, enabled: bool) -> None:
        entry = self._require(domain)
        before = replace(entry)
        entry.spa_fallback = bool(enabled)
        try:
            self.save()
        except BaseException:
            self._restore_entry(entry, before)
            raise

    def set_enabled(self, domain: str, enabled: bool) -> None:
        entry = self._require(domain)
        before = replace(entry)
        entry.enabled = bool(enabled)
        try:
            self.save()
        except BaseException:
            self._restore_entry(entry, before)
            raise

    def set_content(self, domain: str, content_source: Optional[Path]) -> None:
        """Replace a domain's content. The old file is kept until the new state is saved."""
        entry = self._require(domain)
        before = replace(entry)
        previous_file = entry.content_file
        dest: Optional[Path] = None
        if content_source is None:
            moved = self._move_aside([self.content_dir / previous_file] if previous_file else [])
            entry.content_file = None
            entry.content_type = DEFAULT_TYPE
            entry.source_path = None
        else:
            src = Path(content_source)
            if not src.is_file():
                raise RegistryError("קובץ התוכן לא נמצא")
            ext = _check_format(src)
            temp = self._stage_copy(src)
            dest_name = self._content_name(entry.domain, ext, entry)
            dest = self.content_dir / dest_name
            displaced = [self.content_dir / previous_file] if previous_file else []
            moved = self._swap_in(temp, dest, displaced)
            entry.content_file = dest_name
            entry.source_path = str(src.resolve())
            entry.content_type = content_type_for(dest_name)
        try:
            self.save()
        except BaseException:
            self._restore_entry(entry, before)
            self._restore(dest, moved)
            raise
        self._discard(moved)

    def set_default(self, content_source: Optional[Path]) -> None:
        """Replace the default page. The previous page stays in place until the new one is ready."""
        previous_source = self._default_source
        displaced = list(self.content_dir.glob("default.*"))
        if content_source is None:
            moved = self._move_aside(displaced)
            self._default_source = None
            try:
                self.save()
            except BaseException:
                self._default_source = previous_source
                self._restore(None, moved)
                raise
            self._discard(moved)
            return

        src = Path(content_source)
        if not src.is_file():
            raise RegistryError("קובץ ברירת המחדל לא נמצא")
        ext = _check_format(src)
        temp = self._stage_copy(src)
        dest = self.content_dir / f"default{ext}"
        moved = self._swap_in(temp, dest, displaced)
        self._default_source = str(src.resolve())
        try:
            self.save()
        except BaseException:
            self._default_source = previous_source
            self._restore(dest, moved)
            raise
        self._discard(moved)

    def default_path(self) -> Optional[Path]:
        for candidate in sorted(self.content_dir.glob("default.*")):
            if candidate.is_file():
                return candidate
        return None

    def default_content_type(self) -> str:
        path = self.default_path()
        return content_type_for(path.name) if path else DEFAULT_TYPE

    def default_source(self) -> Optional[str]:
        return self._default_source

    # ----- import / export ---------------------------------------------
    def export_data(self) -> dict:
        return {
            "version": 1,
            "default_source": self._default_source,
            "domains": [
                {"domain": e.domain, "enabled": e.enabled, "source_path": e.source_path}
                for e in self.all()
            ],
        }

    def import_data(self, data: dict) -> tuple[int, int, list[str]]:
        """Returns (added, updated, problems). Existing domains are updated, not duplicated."""
        added = updated = 0
        problems: list[str] = []
        for item in data.get("domains", []):
            raw = str(item.get("domain", ""))
            try:
                existing = self.get(raw)
                if existing is None:
                    entry = self.add(raw, strict=False)
                    added += 1
                else:
                    entry = existing
                    updated += 1
                self.set_enabled(entry.domain, bool(item.get("enabled", True)))
                src = item.get("source_path")
                if src:
                    if Path(src).is_file():
                        self.set_content(entry.domain, Path(src))
                    else:
                        problems.append(f"קובץ לא נמצא עבור {entry.domain}: {src}")
            except RegistryError as exc:
                problems.append(str(exc))
        default = data.get("default_source")
        if default:
            if Path(default).is_file():
                try:
                    self.set_default(Path(default))
                except RegistryError as exc:
                    problems.append(str(exc))
            else:
                problems.append(f"דף ברירת המחדל לא נמצא: {default}")
        return added, updated, problems

    # ----- helpers -----------------------------------------------------
    def _require(self, domain: str) -> DomainEntry:
        entry = self.get(domain)
        if entry is None:
            raise RegistryError(f"הדומיין {clean_domain(domain)} לא נמצא")
        return entry
