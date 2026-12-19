"""Where a fleet web app listens, and whether a caller must sign in: one rule for every app.

``remote_access`` is on unless the app's config turns it off. With it on, the
app is reachable from a phone by the PC's name or IP over HTTPS, and every
caller that is not this PC signs in with the app password::

    remote_access off                       -> 127.0.0.1, HTTP        state "off"
    on, no app password set                 -> 127.0.0.1, HTTP        state "no-password"
    on, a certificate in the folder         -> 0.0.0.0,   HTTPS       state "tailnet"
        (any pair not made here: ``tailscale cert``'s, an older CA leaf)
    on, no certificate                      -> 0.0.0.0,   HTTPS       state "self-signed"
        (a self-signed leaf is created once in the folder, then reused)
    on, no usable pair and none can be made -> 127.0.0.1, HTTP        state "no-cert"
        (creating the leaf failed, the pair is unreadable or half of it is missing)

An app is never reachable from another device without sign-in: until a
password is set it stays on loopback, and Settings shows :func:`hint`
("set a password to open this from your phone"). A browser accepts the
self-signed leaf after its warning's Proceed, which is the path the launcher
already serves on; what an untrusted certificate still blocks (installing as an
app, a service worker) is the reason the tailnet certificate stays preferred.

A pair in the folder that this module did not make is never touched. Its own
leaf (common name :data:`COMMON_NAME`) is replaced only when it is about to
expire, so the phone's Proceed is asked again once a year at most.

In the app (``password_set`` from ``src/password.py``'s ``is_configured``)::

    bind = remote_bind.resolve_bind(port, remote_access=remote_access_enabled(cfg),
                                    password_set=password.is_configured(legacy=...))
    # bind.host, bind.port, bind.cert, bind.key -> app.webapp.serve's flags
    # bind.state -> Settings; remote_bind.hint(bind.state) -> its one line

and in the auth check, before anything else::

    if not remote_bind.requires_sign_in(request.client.host if request.client else None,
                                        request.headers):
        return  # this PC: loopback stays free, a proxied or tunnelled request signs in

A ``.bat`` launcher gets the same answer in one line; it prints the flags
``python -m app.webapp.serve`` takes, so a launcher passes them on unchanged::

    python -m src.remote_bind serve-args --port 8130 [--remote-access off]

Vendor-verbatim (manifest key ``remote_bind``). Stdlib, plus ``cryptography``
only when a leaf is read or made. Needs ``src/no_window.py`` and
``src/local_caller.py``; the ``serve-args`` command also reads
``src/password.py``.
"""

from __future__ import annotations

import argparse
import datetime
import ipaddress
import logging
import os
import socket
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.local_caller import is_local_caller
from src.local_caller import is_loopback as is_loopback
from src.no_window import NO_WINDOW

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CERT_DIR = PROJECT_ROOT / "webapp" / "certificates"
CERT_NAME = "cert.pem"
KEY_NAME = "key.pem"
LOOPBACK = "127.0.0.1"
# security-exempt: resolve_bind uses this only with remote access on and an app password set,
# and the app's sign-in then guards every caller but this PC.
EVERY_INTERFACE = "0.0.0.0"
# An app that leaves remote_access out of its config is reachable from the phone.
DEFAULT_REMOTE_ACCESS = True
COMMON_NAME = "Fleet app (self-signed)"
# Under the 398 days Chrome allows a publicly trusted leaf, so no browser treats it as odd for its length.
VALID_DAYS = 397
# Renewing a month early means the phone never meets an expired page between two app starts.
RENEW_WITHIN_DAYS = 30
ICACLS_TIMEOUT_S = 15

STATE_OFF = "off"
STATE_NO_PASSWORD = "no-password"
STATE_TAILNET = "tailnet"
STATE_SELF_SIGNED = "self-signed"
STATE_NO_CERT = "no-cert"
REMOTE_STATES = (STATE_TAILNET, STATE_SELF_SIGNED)

HINTS = {
    STATE_OFF: "Remote access is off: this app opens on this PC only.",
    STATE_NO_PASSWORD: "Set a password to open this from your phone.",
    STATE_TAILNET: "Reachable from your phone over HTTPS; other devices sign in.",
    STATE_SELF_SIGNED: (
        "Reachable from your phone by this PC's address over HTTPS; the browser warns once "
        "about the certificate, tap Proceed. Other devices sign in."
    ),
    STATE_NO_CERT: "The HTTPS certificate could not be created, so this app opens on this PC only; see the app log.",
}


@dataclass(frozen=True)
class Bind:
    host: str
    port: int
    state: str
    cert: Path | None = None
    key: Path | None = None

    @property
    def scheme(self) -> str:
        return "https" if self.cert else "http"

    @property
    def remote(self) -> bool:
        """True when other devices can reach the app, and so must sign in."""
        return self.state in REMOTE_STATES

    @property
    def local_url(self) -> str:
        return f"{self.scheme}://{LOOPBACK}:{self.port}"

    def serve_args(self) -> list[str]:
        """The ``python -m app.webapp.serve`` flags for this bind."""
        args = ["--host", self.host, "--port", str(self.port)]
        if self.cert and self.key:
            args += ["--ssl-certfile", str(self.cert), "--ssl-keyfile", str(self.key)]
        return args


def hint(state: str) -> str:
    """The one Settings line that says what ``state`` means for the owner."""
    return HINTS.get(state, "")


def remote_access_enabled(cfg: Mapping[str, Any]) -> bool:
    """The app's ``remote_access`` setting, on when the key is absent."""
    value = cfg.get("remote_access", DEFAULT_REMOTE_ACCESS)
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(value)


def requires_sign_in(client_host: str | None, headers: Mapping[str, str] | None = None) -> bool:
    """Whether a caller must sign in: everyone but this PC, an unknown caller included.

    Pass the request's ``headers``: a loopback request a local proxy or tunnel
    forwarded then signs in too (:func:`src.local_caller.is_local_caller`).
    Without them the answer rests on the peer address alone, which every
    request through such a proxy passes.
    """
    if headers is None:
        return not is_loopback(client_host)
    return not is_local_caller(client_host, headers)


def machine_names(extra: Iterable[str] = ()) -> list[str]:
    """The names and addresses this PC answers on: hostname, its IPv4 addresses, localhost, loopback, ``extra``."""
    hostname = socket.gethostname()
    try:
        addresses = [info[4][0] for info in socket.getaddrinfo(hostname, None, socket.AF_INET)]
    except OSError as exc:
        logger.warning(f"⚠️ this PC's addresses could not be listed, the certificate names its hostname only: {exc}")
        addresses = []
    seen: list[str] = []
    for name in (hostname, socket.getfqdn(), *addresses, "localhost", LOOPBACK, *extra):
        name = str(name or "").strip()
        if name and name.lower() not in (n.lower() for n in seen):
            seen.append(name)
    return seen


def _restrict_to_user(path: Path) -> None:
    """Leave ``path`` readable by the current user only; best effort, logged when it fails."""
    if sys.platform != "win32":
        os.chmod(path, 0o600)
        return
    user = os.environ.get("USERNAME", "")
    if not user:
        logger.warning("⚠️ key permissions left inherited: USERNAME is not set")
        return
    try:
        result = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
            capture_output=True, text=True, timeout=ICACLS_TIMEOUT_S, creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning(f"⚠️ key permissions left inherited: icacls did not run ({exc})")
        return
    if result.returncode != 0:
        logger.warning(f"⚠️ key permissions left inherited: icacls exited {result.returncode}")


OWN = "own"
OTHER = "other"
UNREADABLE = "unreadable"


def read_leaf(cert_path: Path) -> tuple[str, datetime.datetime | None]:
    """Whose certificate ``cert_path`` is: (``"own"``, its expiry), (``"other"``, None) or (``"unreadable"``, None)."""
    from cryptography import x509  # noqa: PLC0415 - only a certificate read needs it
    from cryptography.x509.oid import NameOID  # noqa: PLC0415

    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except (OSError, ValueError) as exc:
        logger.warning(f"⚠️ {cert_path.name} could not be read, it is left as it is: {exc}")
        return UNREADABLE, None
    names = [a.value for a in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
    if cert.issuer != cert.subject or names != [COMMON_NAME]:
        return OTHER, None
    return OWN, cert.not_valid_after_utc


def create_self_signed(cert_dir: Path, names: Iterable[str]) -> None:
    """Write a self-signed ``cert.pem`` + ``key.pem`` into ``cert_dir`` for ``names``.

    Each file is opened exclusive-create, so a pair that appears meanwhile is
    never overwritten: that raises ``FileExistsError`` and writes nothing.
    """
    from cryptography import x509  # noqa: PLC0415 - only making a leaf needs it
    from cryptography.hazmat.primitives import hashes, serialization  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric import ec  # noqa: PLC0415
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID  # noqa: PLC0415

    entries: list[Any] = []
    for name in names:
        try:
            entries.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            entries.append(x509.DNSName(name))
    # security-exempt: P-256 is the standard web TLS curve (128-bit strength) that every phone
    # browser accepts on this self-signed leaf; the rule asks for a CNSA-level curve.
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, COMMON_NAME)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=VALID_DAYS))
        .add_extension(x509.SubjectAlternativeName(entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = cert_dir / CERT_NAME, cert_dir / KEY_NAME
    cert_dir.mkdir(parents=True, exist_ok=True)  # runtime-write-exempt: webapp/certificates/ (git-ignored) holds the app's HTTPS pair
    key_bytes = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    with open(key_path, "xb") as fh:  # runtime-write-exempt: webapp/certificates/ (git-ignored) holds the app's HTTPS pair
        fh.write(key_bytes)
    _restrict_to_user(key_path)
    try:
        with open(cert_path, "xb") as fh:  # runtime-write-exempt: webapp/certificates/ (git-ignored) holds the app's HTTPS pair
            fh.write(cert.public_bytes(serialization.Encoding.PEM))
    except FileExistsError:
        # The key is ours from a moment ago; without its certificate it is useless.
        key_path.unlink()
        raise
    logger.info(f"✅ self-signed certificate created for {len(entries)} name(s), valid {VALID_DAYS} days")


def _ensure_pair(cert_dir: Path, names: Iterable[str]) -> str | None:
    """Make sure a usable pair is in ``cert_dir``; the state it serves, or None when none could be made."""
    cert_path, key_path = cert_dir / CERT_NAME, cert_dir / KEY_NAME
    if cert_path.is_file() and key_path.is_file():
        try:
            whose, expires = read_leaf(cert_path)
        except ImportError as exc:
            logger.error(f"❌ the certificate cannot be read without cryptography, the app stays on this PC: {exc}")
            return None
        if whose == UNREADABLE:
            logger.warning(f"⚠️ {cert_path} is not a readable certificate, so the app stays on this PC")
            return None
        if whose == OTHER or expires is None:
            return STATE_TAILNET
        left = expires - datetime.datetime.now(datetime.timezone.utc)
        if left > datetime.timedelta(days=RENEW_WITHIN_DAYS):
            return STATE_SELF_SIGNED
        logger.info(f"ℹ️ self-signed certificate expires in {left.days} day(s), making a new one")
        cert_path.unlink()
        key_path.unlink()
    elif cert_path.exists() or key_path.exists():
        logger.warning(f"⚠️ {cert_dir} holds half a certificate pair; it is left as it is, so the app stays on this PC")
        return None
    try:
        create_self_signed(cert_dir, names)
    except (OSError, ValueError, ImportError) as exc:
        logger.error(f"❌ self-signed certificate could not be created, the app stays on this PC: {exc}")
        return None
    return STATE_SELF_SIGNED


def resolve_bind(
    port: int,
    *,
    remote_access: bool,
    password_set: bool,
    cert_dir: Path = CERT_DIR,
    names: Iterable[str] | None = None,
) -> Bind:
    """Where the app listens; makes the self-signed leaf when remote access needs one and none is there."""
    port = int(port)
    if not remote_access:
        return Bind(LOOPBACK, port, STATE_OFF)
    if not password_set:
        return Bind(LOOPBACK, port, STATE_NO_PASSWORD)
    state = _ensure_pair(cert_dir, machine_names() if names is None else names)
    if state is None:
        return Bind(LOOPBACK, port, STATE_NO_CERT)
    return Bind(EVERY_INTERFACE, port, state, cert_dir / CERT_NAME, cert_dir / KEY_NAME)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.remote_bind", description="Print where the web app listens.")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve-args", help="print the app.webapp.serve flags, one line")
    serve.add_argument("--port", type=int, required=True)
    serve.add_argument("--remote-access", choices=("on", "off"), default="on" if DEFAULT_REMOTE_ACCESS else "off")
    serve.add_argument("--cert-dir", type=Path, default=CERT_DIR)
    args = parser.parse_args(argv)

    from src import password  # noqa: PLC0415 - only the command line reads the password store

    bind = resolve_bind(
        args.port,
        remote_access=args.remote_access == "on",
        password_set=password.is_configured(),
        cert_dir=args.cert_dir,
    )
    logger.info(f"ℹ️ remote access: {bind.state} ({hint(bind.state)})")
    sys.stdout.write(" ".join(f'"{a}"' if " " in a else a for a in bind.serve_args()) + "\n")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    sys.exit(main())
