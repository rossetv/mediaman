"""Startup report of the OpenSSL that outbound TLS runs on.

Every outbound HTTPS call (TMDB, OpenAI, Mailgun, OMDb, Plex and the Arrs
over https) goes through ``requests`` → ``urllib3`` → :mod:`ssl` → the
system OpenSSL. From OpenSSL 3.5 the default TLS 1.3 group list leads with
the hybrid post-quantum ``X25519MLKEM768``, and neither CPython 3.12's
``ssl`` module nor urllib3 replaces that list, so a 3.5+ library is what
protects the traffic against harvest-now-decrypt-later. The Docker build
refuses an older OpenSSL; this check only makes the version visible in the
log of a run outside the image (a dev machine, a distro Python).
"""

from __future__ import annotations

import logging
import ssl

logger = logging.getLogger(__name__)

# The first OpenSSL release that offers X25519MLKEM768 by default.
_POST_QUANTUM_OPENSSL = (3, 5)


def openssl_report(version_info: tuple[int, ...], version: str) -> tuple[int, str]:
    """Return the log level and line for the OpenSSL *version_info* names.

    *version_info* is in the shape of :data:`ssl.OPENSSL_VERSION_INFO` and
    *version* in that of :data:`ssl.OPENSSL_VERSION`.
    """
    if tuple(version_info[:2]) >= _POST_QUANTUM_OPENSSL:
        return logging.INFO, f"Outbound TLS uses {version}"
    return (
        logging.WARNING,
        f"Outbound TLS uses {version}, older than OpenSSL 3.5, so it cannot use "
        "post-quantum (ML-KEM) key exchange",
    )


def log_openssl_version() -> None:
    """Log the OpenSSL version once, as a warning if it lacks post-quantum key exchange."""
    level, message = openssl_report(ssl.OPENSSL_VERSION_INFO, ssl.OPENSSL_VERSION)
    logger.log(level, "%s", message)


__all__ = ["log_openssl_version", "openssl_report"]
