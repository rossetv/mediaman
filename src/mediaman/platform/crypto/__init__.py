"""Encryption and HMAC-token signing — facade over aes, tokens and rotation.

Callers import every symbol from mediaman.platform.crypto.

Allowed dependencies: cryptography (AESGCM, HKDF), stdlib hmac,
hashlib, secrets, and mediaman.shared (time helpers only).
Forbidden: no DB access beyond the encrypted settings rows, canary and salt
(via mediaman.platform.crypto.aes and mediaman.platform.crypto.rotation only), no logging of
key material, no imports from mediaman.domain or mediaman.web.
"""

from __future__ import annotations

# ruff: noqa: F401 — this module is a deliberate re-export facade;
# the "unused" imports ARE the public API, and the explicit ``import hmac``
# line is patched by callers via ``mediaman.platform.crypto.hmac.compare_digest``.
# Re-export so ``mediaman.platform.crypto.hmac.compare_digest`` patches still bind —
# the test suite monkeypatches this attribute on the package.
import hmac

from ._aes_key import CryptoError, CryptoInputError
from ._keyring import set_previous_secret_key
from .aes import (
    decrypt_value,
    encrypt_value,
    is_canary_valid,
)
from .rotation import RotationError, RotationReport, reencrypt_settings
from .tokens import (
    EmailChangeTokenPayload,
    UnsubscribeKind,
    device_token_is_of,
    download_token_expired,
    email_change_token_is_from,
    generate_device_token,
    generate_download_token,
    generate_email_change_token,
    generate_keep_token,
    generate_poll_token,
    generate_poster_token,
    generate_session_token,
    generate_turn_on_token,
    generate_tv_resume_ticket,
    generate_unsubscribe_token,
    generate_watch_next_cursor,
    mail_tmdb_image_url,
    sign_poster_url,
    sign_tmdb_image_url,
    site_tmdb_image_url,
    validate_device_token,
    validate_download_token,
    validate_email_change_token,
    validate_keep_token,
    validate_poll_token,
    validate_poster_token,
    validate_tmdb_image_token,
    validate_turn_on_token,
    validate_tv_resume_ticket,
    validate_unsubscribe_token,
    validate_watch_next_cursor,
)

__all__ = [
    "CryptoError",
    "CryptoInputError",
    "EmailChangeTokenPayload",
    "RotationError",
    "RotationReport",
    "UnsubscribeKind",
    "decrypt_value",
    "device_token_is_of",
    "download_token_expired",
    "email_change_token_is_from",
    "encrypt_value",
    "generate_device_token",
    "generate_download_token",
    "generate_email_change_token",
    "generate_keep_token",
    "generate_poll_token",
    "generate_poster_token",
    "generate_session_token",
    "generate_turn_on_token",
    "generate_tv_resume_ticket",
    "generate_unsubscribe_token",
    "generate_watch_next_cursor",
    "is_canary_valid",
    "mail_tmdb_image_url",
    "reencrypt_settings",
    "set_previous_secret_key",
    "sign_poster_url",
    "sign_tmdb_image_url",
    "site_tmdb_image_url",
    "validate_device_token",
    "validate_download_token",
    "validate_email_change_token",
    "validate_keep_token",
    "validate_poll_token",
    "validate_poster_token",
    "validate_tmdb_image_token",
    "validate_turn_on_token",
    "validate_tv_resume_ticket",
    "validate_unsubscribe_token",
    "validate_watch_next_cursor",
]
