"""Bcrypt password hashing, verification, and rotation — re-export barrel.

Owns the "how are passwords hashed
and compared" concern; session persistence lives in
`mediaman.domain.auth.session_store`.

The package holds three concepts, one private module each:

* `._user_crud` — admin-user CRUD (``create_user``, ``list_users``,
  ``delete_user``, ``get_user_email``, ``set_user_email``, the role
  helpers ``get_user_role`` / ``set_user_role`` / ``is_last_admin``,
  ``user_must_change_password``, ``set_must_change_password``) plus the
  `UserExistsError` / `UserRecord` vocabulary.
* `._authenticate` — the credential-verification path
  (``authenticate``, the bare ``verify_password`` check, and their
  short-circuit / bcrypt-verify helpers).
* `._change_password` — password rotation (``change_password`` and
  its pre-/post-transaction guard helpers), and ``reset_password``, an
  admin's reset of another user's password.

The bcrypt-input preparation pipeline, the cached dummy hash, the
rollback sentinels, and the log-field sanitiser live in
`mediaman.domain.auth._password_hash_helpers` — a sibling, not a
package member, because ``reauth.py`` and ``routes/auth.py`` consume it
too. This barrel re-exports the public surface so callers import
from the package, ``from mediaman.domain.auth.password_hash import X``.

Bcrypt 72-byte truncation defence
---------------------------------

``bcrypt.hashpw`` silently truncates its input to 72 bytes — two
different 100-byte passwords whose first 72 bytes match would hash to
the same value, and an attacker who knows this can craft pathological
inputs. We defeat that by pre-hashing any password that exceeds 72
bytes (after Unicode NFKC normalisation) with SHA-256, base64-encoding
the digest (44 bytes — comfortably under bcrypt's limit) and feeding
the result into bcrypt. Two distinct long passwords therefore have
distinct SHA-256 digests and bcrypt sees full-entropy inputs.

The gate is keyed on input length so ``admin_users`` rows
hashed without the pre-hash still verify: any password short
enough for bcrypt to accept directly (≤ 72 bytes) bypasses the pre-hash
on both the set and verify paths and hits the same bytes a plain
``hashpw`` does. No backfill or lazy migration is required — the only
behaviour change is for pathological inputs over 72 bytes, which
nobody could ever have logged in with reliably anyway.

Both ``hashpw`` and ``checkpw`` callers MUST go through
``_prepare_bcrypt_input`` so the pre-hash logic is applied
symmetrically. A mismatch (pre-hash on set, raw on verify or vice
versa) would lock everyone out.
"""

from __future__ import annotations

from mediaman.domain.auth._password_hash_helpers import BCRYPT_ROUNDS
from mediaman.domain.auth.password_hash._authenticate import authenticate, verify_password
from mediaman.domain.auth.password_hash._change_password import change_password, reset_password
from mediaman.domain.auth.password_hash._user_crud import (
    ROLES,
    EmailTakenError,
    LastAdminError,
    UserExistsError,
    UserRecord,
    account_name,
    create_user,
    delete_user,
    existing_username,
    get_password_hash,
    get_user_email,
    get_user_role,
    is_last_admin,
    list_users,
    set_must_change_password,
    set_user_email,
    set_user_role,
    user_must_change_password,
)

__all__ = [
    "BCRYPT_ROUNDS",
    "ROLES",
    "EmailTakenError",
    "LastAdminError",
    "UserExistsError",
    "UserRecord",
    "account_name",
    "authenticate",
    "change_password",
    "create_user",
    "delete_user",
    "existing_username",
    "get_password_hash",
    "get_user_email",
    "get_user_role",
    "is_last_admin",
    "list_users",
    "reset_password",
    "set_must_change_password",
    "set_user_email",
    "set_user_role",
    "user_must_change_password",
    "verify_password",
]
