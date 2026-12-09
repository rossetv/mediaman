"""Startup report of the OpenSSL that outbound TLS runs on.

The Docker build refuses an OpenSSL older than 3.5 (see the Dockerfile); this
only makes the version visible when mediaman runs outside the image.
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
    level, message = openssl_report(ssl.OPENSSL_VERSION_INFO, ssl.OPENSSL_VERSION)
    logger.log(level, "%s", message)


__all__ = ["log_openssl_version", "openssl_report"]
