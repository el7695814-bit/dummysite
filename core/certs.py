"""Local certificate authority and per-domain server certificates.

Validation (stage 2): a certificate counts as valid only if it can be read, is not
expired, names the domain in its Subject Alternative Name, has a private key that matches
it, and was signed by the local CA. Anything else is re-issued.

A broken or expired CA is archived and a new CA is created. The old CA certificate is
kept as ca.crt.old-*, so that purge() can still remove it from the Windows trust store.

The CA and certificates are installed in the current user's trust store only. Nothing is
installed machine-wide, so no administrator rights are needed for this step.
"""

from __future__ import annotations

import datetime as dt
import os
import ssl
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CA_COMMON_NAME = "DummySite Local CA"
CA_VALIDITY_DAYS = 3650
LEAF_VALIDITY_DAYS = 365

# Runner signature: takes a list of arguments, returns (returncode, output).
# Injected so tests can run without touching the real Windows trust store.
Runner = Callable[[Sequence[str]], tuple[int, str]]


class CertificateError(RuntimeError):
    pass


def _default_runner(args: Sequence[str]) -> tuple[int, str]:
    # CREATE_NO_WINDOW stops Windows from opening a console window (needed under pythonw).
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        list(args), capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL, creationflags=flags,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _ec_key():
    return ec.generate_private_key(ec.SECP256R1())


def thumbprint(cert: x509.Certificate) -> str:
    """SHA-1 thumbprint as used by Windows certificate stores, uppercase hex."""
    return cert.fingerprint(hashes.SHA1()).hex().upper()


def _valid_now(cert: x509.Certificate) -> bool:
    now = _now()
    return cert.not_valid_before_utc <= now <= cert.not_valid_after_utc


def _same_key(cert: x509.Certificate, key) -> bool:
    spki = serialization.PublicFormat.SubjectPublicKeyInfo
    der = serialization.Encoding.DER
    return cert.public_key().public_bytes(der, spki) == key.public_key().public_bytes(der, spki)


def _extension(cert: x509.Certificate, cls):
    try:
        return cert.extensions.get_extension_for_class(cls).value
    except x509.ExtensionNotFound:
        return None


@dataclass
class CertificateManager:
    certs_dir: Path
    runner: Runner = _default_runner

    def __post_init__(self) -> None:
        self.certs_dir = Path(self.certs_dir)
        self.certs_dir.mkdir(parents=True, exist_ok=True)

    # ----- paths -------------------------------------------------------
    @property
    def ca_key_path(self) -> Path:
        return self.certs_dir / "ca.key"

    @property
    def ca_cert_path(self) -> Path:
        return self.certs_dir / "ca.crt"

    def _leaf_paths(self, domain: str) -> tuple[Path, Path]:
        return self.certs_dir / f"{domain}.key", self.certs_dir / f"{domain}.crt"

    # ----- file helpers ------------------------------------------------
    @staticmethod
    def _write_key(path: Path, key) -> None:
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        path.write_bytes(pem)

    @staticmethod
    def _load_key(path: Path):
        return serialization.load_pem_private_key(path.read_bytes(), password=None)

    @staticmethod
    def _load_cert(path: Path) -> x509.Certificate:
        return x509.load_pem_x509_certificate(path.read_bytes())

    # ----- validation --------------------------------------------------
    def ca_is_valid(self) -> bool:
        if not (self.ca_key_path.is_file() and self.ca_cert_path.is_file()):
            return False
        try:
            cert = self._load_cert(self.ca_cert_path)
            key = self._load_key(self.ca_key_path)
            basic = _extension(cert, x509.BasicConstraints)
            return bool(basic and basic.ca) and _valid_now(cert) and _same_key(cert, key)
        except Exception:  # noqa: BLE001 - any unreadable or malformed file is simply invalid
            return False

    def leaf_is_valid(self, domain: str) -> bool:
        key_path, cert_path = self._leaf_paths(domain)
        if not (key_path.is_file() and cert_path.is_file() and self.ca_cert_path.is_file()):
            return False
        try:
            cert = self._load_cert(cert_path)
            key = self._load_key(key_path)
            ca = self._load_cert(self.ca_cert_path)
            basic = _extension(cert, x509.BasicConstraints)
            san = _extension(cert, x509.SubjectAlternativeName)
            if basic is None or basic.ca or san is None:
                return False
            if domain not in san.get_values_for_type(x509.DNSName):
                return False
            if not _valid_now(cert) or not _same_key(cert, key):
                return False
            if cert.issuer != ca.subject:
                return False
            ca.public_key().verify(cert.signature, cert.tbs_certificate_bytes,
                                   ec.ECDSA(cert.signature_hash_algorithm))
            return True
        except Exception:  # noqa: BLE001
            return False

    # ----- CA ----------------------------------------------------------
    def _archive_ca(self) -> None:
        """Keep the old CA certificate (so it can be removed from the store later); drop its key."""
        if self.ca_cert_path.exists():
            stamp = _now().strftime("%Y%m%d%H%M%S")
            os.replace(self.ca_cert_path, self.certs_dir / f"ca.crt.old-{stamp}-{uuid.uuid4().hex[:6]}")
        self.ca_key_path.unlink(missing_ok=True)

    def ensure_ca(self) -> x509.Certificate:
        """Return a valid CA certificate, creating a new CA if the current one is missing or broken."""
        if self.ca_key_path.exists() or self.ca_cert_path.exists():
            if self.ca_is_valid():
                return self._load_cert(self.ca_cert_path)
            self._archive_ca()

        key = _ec_key()
        name = x509.Name(
            [
                x509.NameAttribute(NameOID.COMMON_NAME, CA_COMMON_NAME),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "DummySite (local test use)"),
            ]
        )
        now = _now()
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=CA_VALIDITY_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True, content_commitment=False, key_encipherment=False,
                    data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                    encipher_only=False, decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256())
        )
        self._write_key(self.ca_key_path, key)
        self.ca_cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        return cert

    # ----- leaves ------------------------------------------------------
    def issue(self, domain: str) -> None:
        """Issue (or re-issue) a server certificate for one domain, signed by the CA."""
        ca_cert = self.ensure_ca()
        ca_key = self._load_key(self.ca_key_path)

        key = _ec_key()
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, domain)])
        now = _now()
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=LEAF_VALIDITY_DAYS))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True, content_commitment=False, key_encipherment=False,
                    data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
                    encipher_only=False, decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(domain)]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )
        key_path, cert_path = self._leaf_paths(domain)
        self._write_key(key_path, key)
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    def has_leaf(self, domain: str) -> bool:
        key_path, cert_path = self._leaf_paths(domain)
        return key_path.exists() and cert_path.exists()

    def remove_leaf(self, domain: str) -> None:
        for p in self._leaf_paths(domain):
            p.unlink(missing_ok=True)

    def sync(self, enabled_domains: Sequence[str]) -> None:
        """Make certificates match the list: create or repair what is needed, remove stale ones."""
        self.ensure_ca()
        wanted = set(enabled_domains)
        for domain in wanted:
            if not self.leaf_is_valid(domain):
                self.issue(domain)
        for path in self.certs_dir.glob("*.crt"):
            name = path.stem
            if name != "ca" and name not in wanted:
                self.remove_leaf(name)

    # ----- trust store (Windows, current user) -------------------------
    def is_installed(self) -> bool:
        if not self.ca_cert_path.exists():
            return False
        ca = self._load_cert(self.ca_cert_path)
        code, _ = self.runner(["certutil", "-user", "-store", "Root", thumbprint(ca)])
        return code == 0

    @property
    def installed_list_path(self) -> Path:
        return self.certs_dir / "installed-thumbprints.txt"

    def _recorded_thumbprints(self) -> set[str]:
        if not self.installed_list_path.is_file():
            return set()
        return {line.strip() for line in self.installed_list_path.read_text(encoding="utf-8").splitlines() if line.strip()}

    def _record_thumbprint(self, thumb: str) -> None:
        known = self._recorded_thumbprints()
        if thumb not in known:
            known.add(thumb)
            self.installed_list_path.write_text("\n".join(sorted(known)) + "\n", encoding="utf-8")

    def _is_thumb_installed(self, thumb: str) -> bool:
        code, _out = self.runner(["certutil", "-user", "-store", "Root", thumb])
        return code == 0

    def install_ca(self) -> None:
        self.ensure_ca()
        code, out = self.runner(["certutil", "-user", "-addstore", "-f", "Root", str(self.ca_cert_path)])
        if code != 0:
            raise CertificateError(f"התקנת התעודה נכשלה: {out.strip()}")
        self._record_thumbprint(thumbprint(self._load_cert(self.ca_cert_path)))

    def _remove_from_store(self, thumb: str) -> bool:
        code, _out = self.runner(["certutil", "-user", "-delstore", "Root", thumb])
        return code == 0

    def uninstall_ca(self) -> None:
        if not self.ca_cert_path.exists():
            return
        ca = self._load_cert(self.ca_cert_path)
        code, out = self.runner(["certutil", "-user", "-delstore", "Root", thumbprint(ca)])
        # 'not found' is acceptable: the goal is that the CA is absent afterwards.
        if code != 0 and self.is_installed():
            raise CertificateError(f"הסרת התעודה נכשלה: {out.strip()}")

    def purge(self) -> None:
        """Remove every CA this program installed from the trust store, then delete the key material.

        Thumbprints come from three places: the recorded list (survives damaged files), the
        current CA and the archived CAs. Key files are deleted only after the trust store is
        clean, so a failed removal can be retried.
        """
        thumbs = set(self._recorded_thumbprints())
        for path in [self.ca_cert_path, *sorted(self.certs_dir.glob("ca.crt.old-*"))]:
            if path.is_file():
                try:
                    thumbs.add(thumbprint(self._load_cert(path)))
                except Exception:  # noqa: BLE001 - an unreadable file is covered by the recorded list
                    pass
        for thumb in sorted(thumbs):
            self._remove_from_store(thumb)
        remaining = [t for t in sorted(thumbs) if self._is_thumb_installed(t)]
        if remaining:
            raise CertificateError("לא הצלחנו להסיר את התעודה מחנות התעודות. קבצי המפתח נשמרו לניסיון נוסף.")
        for path in self.certs_dir.glob("*"):
            if path.is_file():
                path.unlink(missing_ok=True)

    # ----- TLS -------------------------------------------------------
    def build_ssl_context(self, default_domain: Optional[str] = None) -> ssl.SSLContext:
        """Server TLS context that picks the right certificate by SNI name."""
        base = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        base.minimum_version = ssl.TLSVersion.TLSv1_2
        fallback_domain = default_domain

        def pick(sock, server_name, _ctx):
            name = (server_name or "").lower()
            if not self.has_leaf(name):
                if fallback_domain and self.has_leaf(fallback_domain):
                    name = fallback_domain
                else:
                    return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            key_path, cert_path = self._leaf_paths(name)
            ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
            sock.context = ctx
            return None

        base.sni_callback = pick
        return base
