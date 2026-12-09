"""Domain registry: the list of dummy domains, their content, settings, and import/export.

Storage layout (under the data directory):
    config.json                 -> {"default_source", "show_banner", "settings", "domains"}
    content/<domain>.<ext>      -> copies of content files, one per domain
    content/default.<ext>       -> default page in any supported format (optional)

Validity has two levels:
- valid: the name follows the standard domain format (shown in normal colour);
- runnable: the name can be turned into a system hostname (IDNA, for example Hebrew
  names become xn--... form). Only runnable names are started.
An invalid-looking name that is still runnable is started anyway.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import asdict, dataclass, fields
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


class RegistryError(ValueError):
    """Raised for invalid input (bad domain name, missing file, unsupported format, and so on)."""


def content_type_for(name: str) -> str:
    return CONTENT_TYPES.get(Path(name).suffix.lower(), "application/octet-stream")


def clean_domain(name: str) -> str:
    return (name or "").strip().lower().rstrip(".")


def is_valid_domain(name: str) -> bool:
    return bool(_DOMAIN_RE.match(name or ""))


def to_hostname(name: str) -> Optional[str]:
    """System hostname for a name, or None if the name cannot be used at all.

    Standard IDNA is tried first. A label that IDNA refuses (for example Hebrew letters
    mixed with digits) is converted label by label with punycode, so the service can
    still answer on its xn-- form.
    """
    if not name or any(c.isspace() for c in name) or any(c in "/\\#?@:" for c in name):
        return None
    try:
        return name.encode("idna").decode("ascii").lower()
    except UnicodeError:
        pass
    labels = name.split(".")
    if any(not label for label in labels):
        return None
    out = []
    for label in labels:
        if label.isascii():
            out.append(label.lower())
            continue
        try:
            out.append("xn--" + label.encode("punycode").decode("ascii").lower())
        except UnicodeError:
            return None
    return ".".join(out)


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


@dataclass
class DomainEntry:
    domain: str
    enabled: bool = True
    content_file: Optional[str] = None
    content_type: str = DEFAULT_TYPE
    source_path: Optional[str] = None
    valid: bool = True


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
        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.config_path)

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
        """strict=False keeps a non-standard name as a marked entry instead of refusing it."""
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
        self._domains[name] = entry
        if content_source is not None:
            self._set_content(entry, Path(content_source))
        self.save()
        return entry

    def rename(self, old: str, new: str) -> DomainEntry:
        entry = self._require(old)
        new_name = clean_domain(new)
        if not new_name:
            raise RegistryError("שם הדומיין ריק")
        if new_name != entry.domain and new_name in self._domains:
            raise RegistryError(f"הדומיין {new_name} כבר קיים ברשימה")
        del self._domains[entry.domain]
        entry.domain = new_name
        entry.valid = is_valid_domain(new_name)
        if entry.content_file:
            old_path = self.content_dir / entry.content_file
            new_file = f"{_file_stem(new_name)}{Path(entry.content_file).suffix}"
            if new_file != entry.content_file and old_path.exists():
                os.replace(old_path, self.content_dir / new_file)
            entry.content_file = new_file
        self._domains[new_name] = entry
        self.save()
        return entry

    def remove(self, domain: str) -> None:
        name = clean_domain(domain)
        entry = self._domains.pop(name, None)
        if entry is None:
            raise RegistryError(f"הדומיין {name} לא נמצא")
        if entry.content_file:
            (self.content_dir / entry.content_file).unlink(missing_ok=True)
        self.save()

    def set_enabled(self, domain: str, enabled: bool) -> None:
        self._require(domain).enabled = bool(enabled)
        self.save()

    def set_content(self, domain: str, content_source: Optional[Path]) -> None:
        entry = self._require(domain)
        if content_source is None:
            if entry.content_file:
                (self.content_dir / entry.content_file).unlink(missing_ok=True)
            entry.content_file = None
            entry.content_type = DEFAULT_TYPE
            entry.source_path = None
        else:
            self._set_content(entry, Path(content_source))
        self.save()

    def set_default(self, content_source: Optional[Path]) -> None:
        for old in self.content_dir.glob("default.*"):
            old.unlink(missing_ok=True)
        if content_source is None:
            self._default_source = None
        else:
            src = Path(content_source)
            if not src.is_file():
                raise RegistryError("קובץ ברירת המחדל לא נמצא")
            ext = _check_format(src)
            shutil.copyfile(src, self.content_dir / f"default{ext}")
            self._default_source = str(src.resolve())
        self.save()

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
                entry.enabled = bool(item.get("enabled", True))
                src = item.get("source_path")
                if src:
                    if Path(src).is_file():
                        self._set_content(entry, Path(src))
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
        self.save()
        return added, updated, problems

    # ----- helpers -----------------------------------------------------
    def _require(self, domain: str) -> DomainEntry:
        entry = self.get(domain)
        if entry is None:
            raise RegistryError(f"הדומיין {clean_domain(domain)} לא נמצא")
        return entry

    def _set_content(self, entry: DomainEntry, src: Path) -> None:
        if not src.is_file():
            raise RegistryError("קובץ התוכן לא נמצא")
        ext = _check_format(src)
        dest_name = f"{_file_stem(entry.domain)}{ext}"
        if entry.content_file and entry.content_file != dest_name:
            (self.content_dir / entry.content_file).unlink(missing_ok=True)
        shutil.copyfile(src, self.content_dir / dest_name)
        entry.content_file = dest_name
        entry.source_path = str(src.resolve())
        entry.content_type = content_type_for(dest_name)
