"""Bootstrap configuration from environment variables."""

from __future__ import annotations

import contextlib
import ipaddress
import logging
import os
import secrets
import stat
import time
from dataclasses import dataclass, field


class ConfigError(Exception):
    pass


def _check_trusted_proxy_widths(raw: str) -> None:
    """Raise ConfigError for a trusted-proxy entry wider than IPv4 /8 or IPv6 /7.

    ``*`` and catch-all networks are not rejected here: the startup validator
    drops them with a log line, as it always has.
    """
    from mediaman.platform.rate_limit.ip_resolver import (
        MIN_TRUSTED_PREFIX_V4,
        MIN_TRUSTED_PREFIX_V6,
        trusts_every_address,
        trusts_too_much,
    )

    for entry in raw.split(","):
        token = entry.strip()
        if not token or token == "*":
            continue
        try:
            net = ipaddress.ip_network(token, strict=False)
        except ValueError:
            continue
        if not trusts_every_address(net) and trusts_too_much(net):
            raise ConfigError(
                f"MEDIAMAN_TRUSTED_PROXIES entry {token!r} is too wide: "
                f"ranges wider than IPv4 /{MIN_TRUSTED_PREFIX_V4} or "
                f"IPv6 /{MIN_TRUSTED_PREFIX_V6} are refused"
            )


#: Upper bound on the bytes read from a ``*_FILE`` secret. A real key is under
#: 200 bytes; the cap only exists so a path pointed at the wrong file cannot
#: stall or exhaust memory at startup.
_SECRET_KEY_FILE_MAX_BYTES = 4096

logger = logging.getLogger(__name__)

_GENERATE_HINT = 'Generate one with: python -c "import secrets; print(secrets.token_hex(32))"'


def _read_secret_file(file_var: str, path: str) -> str:
    """Return the stripped contents of the secret file at *path*, named by *file_var*.

    Every error names the path but never the contents: a file holding a
    near-miss key (or the wrong secret entirely) must not end up in logs.

    rationale: the file is opened non-blocking and must be a regular file,
    so a path pointed at a FIFO cannot block startup on ``open`` and one
    pointed at a device such as ``/dev/zero`` is refused before any read.
    Symlinks are followed, as Kubernetes secret mounts rely on them.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        raise ConfigError(f"{file_var} {path!r} cannot be read: {exc.strerror}") from exc
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ConfigError(f"{file_var} {path!r} is not a regular file")
    with os.fdopen(fd, "rb") as fh:
        try:
            raw = fh.read(_SECRET_KEY_FILE_MAX_BYTES + 1)
        except OSError as exc:
            raise ConfigError(f"{file_var} {path!r} cannot be read: {exc.strerror}") from exc
    if len(raw) > _SECRET_KEY_FILE_MAX_BYTES:
        raise ConfigError(
            f"{file_var} {path!r} is larger than "
            f"{_SECRET_KEY_FILE_MAX_BYTES} bytes; it should hold only the key"
        )
    # rationale: the UnicodeDecodeError carries the raw bytes, so the
    # ConfigError is raised outside the ``except`` block. ``from None`` alone
    # would still leave the bytes on ``__context__``.
    text: str | None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text is None:
        raise ConfigError(f"{file_var} {path!r} is not UTF-8 text")
    key = text.strip()
    if not key:
        raise ConfigError(f"{file_var} {path!r} is empty")
    return key


def _secret_from_env(name: str) -> tuple[str, str, str] | None:
    """Return the secret from *name* or from the file named by ``<name>_FILE``.

    The result is ``(secret, variable, where)``: the variable it came from,
    and how to name it in an error, with the path for a file. ``None`` when
    neither is set.

    This is the only place a secret key is read from the environment, so the
    file form works for both keys, the server and every CLI alike.

    An empty value counts as unset: the example compose file always passes
    ``MEDIAMAN_SECRET_KEY=${MEDIAMAN_SECRET_KEY}``, which is blank for an
    operator who uses the file instead. Both set to non-empty values is an
    error rather than a precedence rule, since guessing which one the
    operator meant could silently start with the wrong key.
    """
    file_var = f"{name}_FILE"
    value = os.environ.get(name, "")
    path = os.environ.get(file_var, "").strip()
    if value and path:
        raise ConfigError(f"{name} and {file_var} are both set; set only one")
    if path:
        return _read_secret_file(file_var, path), file_var, f"The key in {file_var} {path!r}"
    if value:
        return value, name, name
    return None


#: The key mediaman writes for itself when neither key variable is set.
_KEY_FILE_NAME = "secret.key"


def _warn_if_key_file_readable(path: str) -> None:
    """Log one warning when group or others can read the key file."""
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        return
    if mode & 0o077:
        logger.warning(
            "The key file %s is readable by other users (mode %o); run chmod 600 on it",
            path,
            mode,
        )


def _data_dir_key(data_dir: str) -> tuple[str, str, str]:
    """Return the key kept in *data_dir*, writing a new one on a fresh install.

    A new key is written only while no ``mediaman.db`` exists: an install
    whose key went missing must not start on a new one, or every secret it
    saved could no longer be read.
    """
    path = os.path.join(data_dir, _KEY_FILE_NAME)
    where = f"The key in {path!r}"
    has_db = os.path.lexists(os.path.join(data_dir, "mediaman.db"))
    if os.path.lexists(path):
        found = _wait_for_key(path)
        if has_db or not _abandoned(found):
            _warn_if_key_file_readable(path)
            return _read_secret_file("The key file", path), path, where
        # A first start killed between creating the file and writing its key left it empty.
        with contextlib.suppress(OSError):
            if found is not None and os.lstat(path).st_ino == found.st_ino:
                os.unlink(path)
        logger.warning("Found %s empty and unwritten; writing a new key", path)
    elif has_db:
        raise ConfigError(
            "MEDIAMAN_SECRET_KEY or MEDIAMAN_SECRET_KEY_FILE must be set, "
            f"or put back {path}. {_GENERATE_HINT}"
        )
    key = secrets.token_hex(32)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        os.makedirs(data_dir, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(key + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        # rationale: a hard link publishes the whole file or fails, so two
        # processes starting at once both end on the one key that won.
        try:
            os.link(tmp, path)
        except FileExistsError:
            return _read_secret_file("The key file", path), path, where
        except OSError:
            # SMB/CIFS and some FUSE mounts cannot make hard links.
            won = _write_key_exclusive(path, key)
            if not won:
                return _read_written_key(path), path, where
    except OSError as exc:
        raise ConfigError(
            f"MEDIAMAN_SECRET_KEY or MEDIAMAN_SECRET_KEY_FILE must be set: no key "
            f"could be written to {path} ({exc.strerror}). {_GENERATE_HINT}"
        ) from exc
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
    logger.info(
        "Wrote a new secret key to %s; back it up on its own, apart from the database backup", path
    )
    return key, path, where


def _write_key_exclusive(path: str, key: str) -> bool:
    """Create *path* holding *key*, mode 0600; False when another start made it first."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(key + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        # A half-written key must not be left for the next start to read.
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise
    return True


#: An empty key file this old has no start still writing to it.
_ABANDONED_KEY_SECONDS = 10.0


def _wait_for_key(path: str) -> os.stat_result | None:
    """The key file's lstat once it holds something, or after a brief wait while it stays empty.

    Without a hard link the file appears before its key is in it, so a start
    that lost the race can find it empty for a moment.
    """
    found = None
    for _ in range(40):
        try:
            found = os.lstat(path)
        except OSError:
            return None
        if found.st_size > 0:
            break
        time.sleep(0.05)
    return found


def _abandoned(found: os.stat_result | None) -> bool:
    """Whether *found* is an empty regular file no start has written to for a while."""
    return (
        found is not None
        and stat.S_ISREG(found.st_mode)
        and found.st_size == 0
        and time.time() - found.st_mtime > _ABANDONED_KEY_SECONDS
    )


def _read_written_key(path: str) -> str:
    """Read the key another start is writing to *path*, waiting briefly while it is empty."""
    _wait_for_key(path)
    return _read_secret_file("The key file", path)


def _warn_if_key_file_differs(data_dir: str, secret: str, variable: str) -> None:
    """Warn when ``<data_dir>/secret.key`` holds a key other than the one *variable* gave.

    Neither key is logged. Without the warning, removing the variable later
    starts mediaman on the file's key, which cannot read the saved settings.
    """
    path = os.path.join(data_dir, _KEY_FILE_NAME)
    if not os.path.lexists(path):
        return
    try:
        on_disk = _read_secret_file("The key file", path)
    except ConfigError:
        return
    if secrets.compare_digest(on_disk.encode(), secret.encode()):
        return
    logger.warning(
        "%s holds a different key from %s, which is the one in use. A start "
        "without %s would use the file's key and could not read your saved "
        "settings. Put the same key in the file: see 'Your own key' in docs/install.md.",
        path,
        variable,
        variable,
    )


def _check_secret_strength(where: str, secret: str, *, warn_patterned: bool = True) -> None:
    """Raise ConfigError naming *where* when *secret* fails the minimum-entropy bar; warn when it
    passes but follows a pattern, unless *warn_patterned* is false."""
    from mediaman.platform.crypto._aes_key import _is_secret_key_patterned, _is_secret_key_strong

    if not _is_secret_key_strong(secret):
        raise ConfigError(
            f"{where} looks weak. Use at least 64 hex chars "
            "(256 bits from secrets.token_hex(32)) or 43+ URL-safe "
            f"base64 chars. {_GENERATE_HINT}"
        )
    if warn_patterned and _is_secret_key_patterned(secret):
        # Only a warning: refusing would lock out an install whose settings are encrypted with it.
        logger.warning(
            "%s follows a pattern and may be guessable. Rotate it to a random key "
            "with mediaman-rotate-key. %s",
            where,
            _GENERATE_HINT,
        )


@dataclass(frozen=True)
class Config:
    """Bootstrap configuration — loaded once at startup from env vars.

    All values are validated at construction time so the app fails loudly
    on startup rather than silently misbehaving at runtime.

    ``bind_host`` is intentionally an empty string by default — meaning
    "no operator override." mediaman.main.cli_main then calls
    mediaman.main._resolve_bind_host so the bind address can be
    Docker-aware (``0.0.0.0`` inside a container, ``127.0.0.1`` on bare
    metal). Operators who want a specific address must set
    ``MEDIAMAN_BIND_HOST`` explicitly.

    ``data_dir`` defaults to ``/data`` because the canonical deployment
    target is the container image (the Dockerfile owns ``/data`` and
    ``VOLUME``-declares it). On bare-metal installs the default will fail
    on most distros — operators must set ``MEDIAMAN_DATA_DIR`` to a
    directory the runtime user can write.

    ``MEDIAMAN_DELETE_ROOTS`` is read by
    ``mediaman.platform.storage.configured_delete_roots`` when needed (it is not
    threaded through this dataclass). Adding a stale ``delete_roots`` field here
    would imply a single source of truth that does not exist in practice
    and risks divergence between this snapshot and the live env var on
    each deletion.
    """

    # Both keys are kept out of repr so a logged or printed Config does not show them.
    secret_key: str = field(repr=False)
    port: int = 8282
    data_dir: str = "/data"
    bind_host: str = ""
    trusted_proxies: str = ""
    # ``MEDIAMAN_SECRET_KEY_PREVIOUS``: the key being rotated away from, or None.
    secret_key_previous: str | None = field(default=None, repr=False)


def load_config() -> Config:
    """Load and validate configuration from environment variables.

    Only bootstrap config lives here. All other settings
    (Plex, TMDB, mail, etc.) are stored in the database
    and managed via the Settings UI.

    The secret key comes from ``MEDIAMAN_SECRET_KEY`` or from the file
    named by ``MEDIAMAN_SECRET_KEY_FILE`` (see _secret_from_env); with
    neither set, from ``<data_dir>/secret.key`` (see _data_dir_key).
    Either way it must pass a minimum-entropy check — the
    value is the root of every downstream security property (AES key
    derivation, HMAC token signing, session cookie integrity), so
    accepting a low-entropy input here would silently invalidate
    every other guarantee in the app. ``MEDIAMAN_SECRET_KEY_PREVIOUS``
    (or ``MEDIAMAN_SECRET_KEY_PREVIOUS_FILE``), set only while rotating
    the key, must pass the same check and differ
    from it.

    Raises ConfigError with a clear message on any invalid value
    so operators see an actionable error rather than a cryptic crash.
    """
    data_dir = os.environ.get("MEDIAMAN_DATA_DIR", "/data").strip()
    if not data_dir:
        raise ConfigError("MEDIAMAN_DATA_DIR must not be empty")

    current = _secret_from_env("MEDIAMAN_SECRET_KEY")
    from_env = current is not None
    if current is None:
        current = _data_dir_key(data_dir)
    secret_key, current_var, current_where = current
    _check_secret_strength(current_where, secret_key)
    if from_env:
        _warn_if_key_file_differs(data_dir, secret_key, current_var)

    # Set only while rotating the key; see docs/install.md. It is held to the
    # same bar: a weak old key accepted here would still pass links as valid.
    secret_key_previous: str | None = None
    previous = _secret_from_env("MEDIAMAN_SECRET_KEY_PREVIOUS")
    if previous is not None:
        secret_key_previous, previous_var, previous_where = previous
        # No pattern warning: this key is the one being rotated away from.
        _check_secret_strength(previous_where, secret_key_previous, warn_patterned=False)
        if secret_key_previous == secret_key:
            raise ConfigError(
                f"{previous_var} is the same as {current_var}. Set it to "
                "the old key while rotating, or remove it."
            )

    raw_port = os.environ.get("MEDIAMAN_PORT", "8282").strip()
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise ConfigError(f"MEDIAMAN_PORT must be an integer, got {raw_port!r}") from exc
    if not (1 <= port <= 65535):
        raise ConfigError(f"MEDIAMAN_PORT must be between 1 and 65535, got {port}")

    # Empty string means "unset" — let cli_main fall through to
    # _resolve_bind_host() which is Docker-aware. That way a fresh
    # container deployment binds to 0.0.0.0 (the only address reachable
    # via the published port) rather than wedging on 127.0.0.1 and
    # presenting a "healthy but unreachable" service.
    bind_host = os.environ.get("MEDIAMAN_BIND_HOST", "").strip()

    trusted_proxies = os.environ.get("MEDIAMAN_TRUSTED_PROXIES", "").strip()

    _check_trusted_proxy_widths(trusted_proxies)

    # ``MEDIAMAN_DELETE_ROOTS`` is intentionally not snapshotted here —
    # it is read on demand by
    # mediaman.platform.storage.configured_delete_roots. See the Config docstring.

    return Config(
        secret_key=secret_key,
        port=port,
        data_dir=data_dir,
        bind_host=bind_host,
        trusted_proxies=trusted_proxies,
        secret_key_previous=secret_key_previous,
    )


def auto_move_enabled() -> bool:
    """Whether mediaman moves titles by itself: not with ``MEDIAMAN_AUTO_MOVE=off``."""
    return os.environ.get("MEDIAMAN_AUTO_MOVE", "").strip().lower() != "off"
