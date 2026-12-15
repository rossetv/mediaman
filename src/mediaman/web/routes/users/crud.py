from __future__ import annotations

import logging
import secrets
import sqlite3
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import BaseModel, ConfigDict
from starlette.responses import Response

from mediaman.core.audit import security_event
from mediaman.db import get_db
from mediaman.services.mail.sending import MailSender
from mediaman.services.plex_link import repository as plex_links
from mediaman.services.rate_limit import RateLimiter, get_client_ip
from mediaman.web.auth._password_hash_helpers import _sanitise_log_field
from mediaman.web.auth.email_change import (
    cancel_email_change,
    pending_email_of,
    start_email_change,
)
from mediaman.web.auth.login_lockout import admin_unlock_with_audit
from mediaman.web.auth.middleware import get_current_admin, get_current_user
from mediaman.web.auth.password_hash import (
    EmailTakenError,
    LastAdminError,
    UserExistsError,
    create_user,
    delete_user,
    existing_username,
    get_user_email,
    get_user_role,
    is_last_admin,
    list_users,
    reset_password,
    set_user_email,
    set_user_role,
)
from mediaman.web.auth.password_hash._user_crud import EmailRequiredError
from mediaman.web.auth.password_policy import password_issues
from mediaman.web.auth.reauth import has_recent_reauth
from mediaman.web.auth.user_crud import find_username_by_user_id
from mediaman.web.cookies import read_session_token
from mediaman.web.models.users import CreateUserBody, UpdateEmailBody
from mediaman.web.repository.avatars import avatar_urls
from mediaman.web.responses import respond_err, respond_failure, respond_ok
from mediaman.web.routes._ids import RowId
from mediaman.web.routes.tv import end_plays_of
from mediaman.web.routes.users.email_change import link_sender, mail_link
from mediaman.web.routes.users.passwords import rules_of
from mediaman.web.routes.users.rate_limits import (
    _UNTICKETED_LIMITER,
    _USER_CREATE_LIMITER,
    _USER_MGMT_LIMITER,
    too_many,
)

logger = logging.getLogger(__name__)

router = APIRouter()

#: RFC 5321's cap on a whole address, in octets, as core.email_validation counts it.
_EMAIL_MAX_OCTETS = 320


#: Also the answer to an address another user holds: it says neither which it was nor whose.
_REFUSED_ADDRESS = "That address can’t be used here. Check it, or use another."


def _email_refused(address: str, exc: ValueError) -> Response:
    """The answer to an address that cannot be stored, in words a person reads; the detail goes to the log."""
    logger.info("user.email_refused reason=%s", _sanitise_log_field(str(exc))[:200])
    if len(address.strip().encode("utf-8")) > _EMAIL_MAX_OCTETS:
        message = "That address is too long. Use a shorter one."
    else:
        message = _REFUSED_ADDRESS
    return respond_err("invalid_email", status=400, message=message)


_LAST_ADMIN_MESSAGE = "There must be at least one admin. Make someone else an admin first."


def _email_kept() -> Response:
    return respond_err(
        "email_required",
        status=400,
        message="An email address can be changed but not removed.",
    )


class _CreateUserBody(CreateUserBody):
    # The API default stays admin so existing callers keep minting admins; the
    # Settings form always sends the role it shows (Viewer preselected).
    role: Literal["admin", "viewer"] = "admin"


class _UpdateRoleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["admin", "viewer"]


def _reserve(
    request: Request,
    limiter: RateLimiter,
    admin: str,
    session_token: str | None,
    action: str,
    *,
    audited: bool = False,
    target_id: int | None = None,
    what: str = "Too many changes.",
) -> float | Response:
    """Count one try of *action* against *limiter*, or return the refusal of it.

    Without a recent reauth ticket the action's own limit is only looked at, since the front-end
    asks first and comes back once it has the ticket; such tries have a limit of their own.
    """
    conn = get_db()
    actor = _sanitise_log_field(admin)
    ticketed = has_recent_reauth(conn, session_token, admin)
    if not ticketed and not _UNTICKETED_LIMITER.check(admin):
        refusal = too_many(_UNTICKETED_LIMITER, admin, "Too many tries.")
    else:
        reserved = limiter.reserve(admin)
        if reserved is not None and ticketed:
            return reserved
        if reserved is not None:
            limiter.release(admin, reserved)
            logger.warning("%s_rejected actor=%s reason=reauth_required", action, actor)
            return respond_err(
                "reauth_required",
                status=403,
                message="Recent password re-authentication required",
                reauth_required=True,
            )
        refusal = too_many(limiter, admin, what)
    logger.warning("%s_throttled actor=%s", action, actor)
    if audited:
        security_event(
            conn,
            event=f"{action}.rate_limited",
            actor=admin,
            ip=get_client_ip(request),
            detail=None if target_id is None else {"target_id": target_id},
        )
    return refusal


@router.get("/api/users")
def api_list_users(admin: str = Depends(get_current_admin)) -> dict[str, object]:
    conn = get_db()
    linked = {link["username"]: link["linked_at"] for link in plex_links.linked_users(conn)}
    people = list_users(conn)
    pictures = avatar_urls(conn, [user["id"] for user in people])
    users = [
        {
            **user,
            "plex_linked_at": linked.get(user["username"]),
            "avatar_url": pictures[user["id"]],
        }
        for user in people
    ]
    return {"users": users, "current": admin}


@router.post("/api/users")
def api_create_user(
    request: Request,
    body: _CreateUserBody,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Create a new user with the given role. Requires a recent reauth ticket, so a stolen
    session cookie cannot mint a permanent account that survives session rotation. The new
    user must choose their own password at first sign-in, since the admin knows this one.
    """
    reserved = _reserve(
        request,
        _USER_CREATE_LIMITER,
        admin,
        session_token,
        "user.create",
        what="Too many new users.",
    )
    if isinstance(reserved, Response):
        return reserved
    conn = get_db()

    username = body.username.strip()
    password = body.password

    if not username or len(username) < 3 or len(username) > 64:
        _USER_CREATE_LIMITER.release(admin, reserved)
        return respond_err(
            "invalid_username", status=400, message="Username must be between 3 and 64 characters"
        )

    issues = password_issues(password, username=username)
    if issues:
        _USER_CREATE_LIMITER.release(admin, reserved)
        return respond_err(
            "weak_password",
            status=400,
            message="Password does not meet the strength policy",
            issues=issues,
            field="password",
            rules=rules_of(issues),
        )

    # Refused before the costly hash, so that refusals which do not count stay cheap.
    existing = existing_username(conn, username)
    if existing is not None:
        _USER_CREATE_LIMITER.release(admin, reserved)
        return respond_failure(f"User '{existing}' already exists", status=409)

    # Audit fail-closed: write the audit row and the create_user mutation
    # in one transaction so we never have a "user created but no audit
    # trail" outcome. ``create_user`` owns the BEGIN IMMEDIATE so the
    # bcrypt hash is computed before the writer lock is held.
    try:
        create_user(
            conn,
            username,
            password,
            role=body.role,
            must_change_password=True,
            audit_actor=admin,
            audit_ip=get_client_ip(request),
        )
    except UserExistsError as e:
        return respond_failure(str(e), status=409)
    except sqlite3.Error:
        logger.exception(
            "user.create failed actor=%s username=%s",
            _sanitise_log_field(admin),
            _sanitise_log_field(username),
        )
        return respond_err(
            "internal_error", status=500, message="Couldn’t add the user. Try again."
        )
    logger.info(
        "user.created actor=%s new_user=%s role=%s",
        _sanitise_log_field(admin),
        _sanitise_log_field(username),
        body.role,
    )
    return respond_ok({"username": username})


@router.delete("/api/users/{user_id}")
def api_delete_user(
    user_id: RowId,
    request: Request,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Delete an admin user (not yourself). Requires a recent reauth ticket, so a stolen
    session cookie alone cannot delete other admins.
    """
    reserved = _reserve(
        request,
        _USER_MGMT_LIMITER,
        admin,
        session_token,
        "user.delete",
        audited=True,
        target_id=user_id,
    )
    if isinstance(reserved, Response):
        return reserved
    conn = get_db()
    client_ip = get_client_ip(request)
    target_username = find_username_by_user_id(conn, user_id)
    if target_username is not None and is_last_admin(conn, target_username):
        _USER_MGMT_LIMITER.release(admin, reserved)
        return respond_err("last_admin", status=400, message=_LAST_ADMIN_MESSAGE)
    try:
        deleted = delete_user(
            conn,
            user_id,
            admin,
            audit_actor=admin,
            audit_ip=client_ip,
        )
    except sqlite3.Error:
        logger.exception(
            "user.delete failed actor=%s target_id=%d", _sanitise_log_field(admin), user_id
        )
        return respond_err(
            "internal_error", status=500, message="Couldn’t delete the user. Try again."
        )
    if deleted:
        if target_username is not None:
            end_plays_of(target_username, by=admin)
        logger.info("user.deleted actor=%s target_id=%d", _sanitise_log_field(admin), user_id)
        return respond_ok()
    _USER_MGMT_LIMITER.release(admin, reserved)
    message = (
        "You can’t delete your own account."
        if target_username == admin
        else "This user no longer exists."
    )
    return respond_err("cannot_delete", status=400, message=message)


@router.patch("/api/users/{user_id}/role")
def api_set_user_role(
    user_id: RowId,
    body: _UpdateRoleBody,
    request: Request,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Change another user's role. Requires a recent reauth ticket, like delete: a stolen
    session cookie alone must not promote an account to admin. Refuses to change your own
    role and to demote the last admin.
    """
    reserved = _reserve(request, _USER_MGMT_LIMITER, admin, session_token, "user.role")
    if isinstance(reserved, Response):
        return reserved
    conn = get_db()
    client_ip = get_client_ip(request)

    target_username = find_username_by_user_id(conn, user_id)
    if target_username is None:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return respond_err("not_found", status=404, message="User not found")
    if target_username == admin:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return respond_err(
            "cannot_change_own_role", status=400, message="You cannot change your own role"
        )
    try:
        set_user_role(conn, target_username, body.role, audit_actor=admin, audit_ip=client_ip)
    except LastAdminError:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return respond_err("last_admin", status=400, message=_LAST_ADMIN_MESSAGE)
    except sqlite3.Error:
        logger.exception(
            "user.role failed actor=%s target_id=%d", _sanitise_log_field(admin), user_id
        )
        return respond_err(
            "internal_error", status=500, message="Couldn’t change the role. Try again."
        )
    logger.info(
        "user.role_changed actor=%s target=%s role=%s",
        _sanitise_log_field(admin),
        _sanitise_log_field(target_username),
        body.role,
    )
    return respond_ok({"role": body.role})


@router.patch("/api/users/me/email")
def api_set_my_email(
    body: UpdateEmailBody,
    request: Request,
    background: BackgroundTasks,
    username: str = Depends(get_current_user),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Set or change the signed-in user's notification email; once set it cannot be removed.
    Needs a recent reauth ticket. A sign-in made in the last few minutes counts as one, so a
    stolen cookie is stopped only once that window has passed.

    Where mail can be sent, a new address waits for the link mailed to it, and the answer is the
    same whether another account holds it or not; elsewhere the change is made at once.
    """
    reserved = _reserve(
        request, _USER_MGMT_LIMITER, username, session_token, "user.email_update", audited=True
    )
    if isinstance(reserved, Response):
        return reserved
    conn = get_db()
    client_ip = get_client_ip(request)
    secret_key = request.app.state.config.secret_key
    typed = body.email.strip()
    current = get_user_email(conn, username)
    sender = link_sender(conn, secret_key)
    if sender is not None and typed and typed.lower() != (current or "").lower():
        if not sender[1]:
            _USER_MGMT_LIMITER.release(username, reserved)
            return _no_site_address(conn, username)
        return _ask_by_link(request, background, username, typed, reserved, sender)

    try:
        changed = set_user_email(
            conn, username, body.email, audit_actor=username, audit_ip=client_ip
        )
    except ValueError as exc:
        _USER_MGMT_LIMITER.release(username, reserved)
        return _email_refused(body.email, exc)
    except EmailRequiredError:
        _USER_MGMT_LIMITER.release(username, reserved)
        return _email_kept()
    except EmailTakenError:
        logger.warning("user.email_update_rejected actor=%s", _sanitise_log_field(username))
        return respond_err("invalid_email", status=400, message=_REFUSED_ADDRESS)
    except sqlite3.Error:
        logger.exception("user.email_update failed actor=%s", _sanitise_log_field(username))
        return respond_err(
            "internal_error", status=500, message="Couldn’t change the email. Try again."
        )

    if not changed:
        # Only the letter case differs: nothing was changed that the limit is there to slow.
        _USER_MGMT_LIMITER.release(username, reserved)
    logger.info("user.email_updated actor=%s", _sanitise_log_field(username))
    return respond_ok()


def _no_site_address(conn: sqlite3.Connection, username: str) -> Response:
    """The answer to any change of one's own address while mail is set up but no link could be
    opened: the same whatever the address, so it tells nothing of other accounts."""
    if get_user_role(conn, username) == "admin":
        message = (
            "Changing your email needs the site address: set the Base URL in Settings, "
            "under General & Schedule, then try again."
        )
    else:
        message = "Changing your email needs the site address set in Settings. Ask an admin."
    return respond_err("site_address_missing", status=409, message=message)


def _ask_by_link(
    request: Request,
    background: BackgroundTasks,
    username: str,
    email: str,
    reserved: float,
    sender: tuple[MailSender, str],
) -> Response:
    """Hold *email* as the address *username* is changing to and mail it the link, unless
    another account holds it; the answer says neither."""
    try:
        change = start_email_change(get_db(), username, email, audit_ip=get_client_ip(request))
    except ValueError as exc:
        _USER_MGMT_LIMITER.release(username, reserved)
        return _email_refused(email, exc)
    except sqlite3.Error:
        logger.exception("user.email_change failed actor=%s", _sanitise_log_field(username))
        return respond_err(
            "internal_error", status=500, message="Couldn’t change the email. Try again."
        )
    if change is None:
        return respond_err("not_found", status=404, message="User not found")
    mail_link(background, sender, change, request.app.state.config.secret_key)
    logger.info("user.email_change_asked actor=%s", _sanitise_log_field(username))
    return respond_ok({"pending": change.email})


@router.post("/api/users/me/email/resend")
def api_resend_my_email_link(
    request: Request,
    background: BackgroundTasks,
    username: str = Depends(get_current_user),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Mail the link for the address the signed-in user is waiting to confirm again; the link
    sent before stops working."""
    reserved = _reserve(
        request, _USER_MGMT_LIMITER, username, session_token, "user.email_update", audited=True
    )
    if isinstance(reserved, Response):
        return reserved
    conn = get_db()
    pending = pending_email_of(conn, username)
    sender = link_sender(conn, request.app.state.config.secret_key)
    if pending is not None and (sender is None or not sender[1]):
        # No link could be sent or opened, so the change can never be confirmed.
        cancel_email_change(conn, username)
        pending = None
    if pending is None or sender is None:
        _USER_MGMT_LIMITER.release(username, reserved)
        return respond_err(
            "nothing_pending",
            status=409,
            message="There’s no change waiting. Enter the address again.",
        )
    return _ask_by_link(request, background, username, pending, reserved, sender)


@router.delete("/api/users/me/email/pending")
def api_cancel_my_email_change(
    request: Request, username: str = Depends(get_current_user)
) -> Response:
    """Drop the address the signed-in user is waiting to confirm; its link stops working.
    Counted against the same limit as asking, with no reauth: it only takes a change back."""
    reserved = _USER_MGMT_LIMITER.reserve(username)
    if reserved is None:
        logger.warning("user.email_change_cancel_throttled actor=%s", _sanitise_log_field(username))
        return too_many(_USER_MGMT_LIMITER, username, "Too many changes.")
    cancel_email_change(get_db(), username, audit_ip=get_client_ip(request))
    logger.info("user.email_change_cancelled actor=%s", _sanitise_log_field(username))
    return respond_ok()


@router.patch("/api/users/{user_id}/email")
def api_set_user_email(
    user_id: RowId,
    body: UpdateEmailBody,
    request: Request,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Set or change another user's notification email; once set it cannot be removed.
    Requires a recent reauth ticket, like a role change. A newsletter subscriber's address may
    be given, another user's never.
    """
    reserved = _reserve(
        request,
        _USER_MGMT_LIMITER,
        admin,
        session_token,
        "user.email_update",
        audited=True,
        target_id=user_id,
    )
    if isinstance(reserved, Response):
        return reserved
    conn = get_db()
    client_ip = get_client_ip(request)

    target_username = find_username_by_user_id(conn, user_id)
    if target_username is None:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return respond_err("not_found", status=404, message="User not found")
    if target_username == admin:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return respond_err(
            "cannot_change_own_email", status=400, message="Change your own email on your Profile"
        )
    try:
        changed = set_user_email(
            conn,
            target_username,
            body.email,
            audit_actor=admin,
            audit_ip=client_ip,
        )
    except ValueError as exc:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return _email_refused(body.email, exc)
    except EmailRequiredError:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return _email_kept()
    except EmailTakenError:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return respond_err("email_taken", status=409, message="Another user has this address.")
    except sqlite3.Error:
        logger.exception(
            "user.email_update failed actor=%s target_id=%d", _sanitise_log_field(admin), user_id
        )
        return respond_err(
            "internal_error", status=500, message="Couldn’t change the email. Try again."
        )
    if not changed:
        _USER_MGMT_LIMITER.release(admin, reserved)
    email = body.email.strip() or None
    logger.info(
        "user.email_updated actor=%s target=%s",
        _sanitise_log_field(admin),
        _sanitise_log_field(target_username),
    )
    return respond_ok({"email": email})


@router.post("/api/users/{user_id}/unlock")
def api_unlock_user(
    user_id: RowId,
    request: Request,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Clear the lockout for an admin account.

    An unauthenticated attacker can hammer the login endpoint to hold an admin at the
    24-hour lock indefinitely; this lets a fellow admin (after a recent reauth) clear it.
    Refuses to unlock yourself, since a caller with a session gains nothing and it only
    obscures audit trails, and refuses unknown user IDs so existing IDs do not leak.
    """
    reserved = _reserve(request, _USER_MGMT_LIMITER, admin, session_token, "user.unlock")
    if isinstance(reserved, Response):
        return reserved
    conn = get_db()

    # rationale: admin_users is the auth module's table; routes
    # read it through the sanctioned helper instead of a raw SELECT.
    target_username = find_username_by_user_id(conn, user_id)
    if target_username is None:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return respond_err("not_found", status=404, message="User not found")
    if target_username == admin:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return respond_err(
            "cannot_unlock_self", status=400, message="You can’t unlock your own account."
        )

    try:
        was_locked, _ = admin_unlock_with_audit(
            conn,
            target_username,
            audit_actor=admin,
            audit_ip=get_client_ip(request),
            target_id=user_id,
        )
    except sqlite3.Error:
        logger.exception(
            "user.unlock failed actor=%s target_id=%d", _sanitise_log_field(admin), user_id
        )
        return respond_err(
            "internal_error", status=500, message="Couldn’t unlock the account. Try again."
        )
    logger.info(
        "user.unlocked actor=%s target=%s had_lock=%s",
        _sanitise_log_field(admin),
        _sanitise_log_field(target_username),
        was_locked,
    )
    return respond_ok({"had_lock": was_locked})


#: Letters and digits a person cannot mistake for one another when reading them out.
_TEMP_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _temp_password(username: str) -> str:
    """A random password meeting the strength policy, in groups of four to read out."""
    while True:
        chars = "".join(secrets.choice(_TEMP_ALPHABET) for _ in range(16))
        password = "-".join(chars[i : i + 4] for i in range(0, 16, 4))
        if not password_issues(password, username=username):
            return password


@router.post("/api/users/{user_id}/reset-password")
def api_reset_password(
    user_id: RowId,
    request: Request,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Give another user a temporary password, shown once to the admin, which they must change
    at their next sign-in; every session of theirs ends. Requires a recent reauth ticket, so a
    stolen session cookie alone cannot take over another account. Refuses your own account,
    whose password is changed on Profile with the old one.
    """
    reserved = _reserve(
        request,
        _USER_MGMT_LIMITER,
        admin,
        session_token,
        "user.password_reset",
        audited=True,
        target_id=user_id,
    )
    if isinstance(reserved, Response):
        return reserved
    conn = get_db()
    target_username = find_username_by_user_id(conn, user_id)
    if target_username is None:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return respond_err("not_found", status=404, message="User not found")
    if target_username == admin:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return respond_err(
            "cannot_reset_own_password",
            status=400,
            message="Change your own password on your Profile",
        )
    password = _temp_password(target_username)
    try:
        reset = reset_password(
            conn, target_username, password, audit_actor=admin, audit_ip=get_client_ip(request)
        )
    except sqlite3.Error:
        logger.exception(
            "user.password_reset failed actor=%s target_id=%d", _sanitise_log_field(admin), user_id
        )
        return respond_err(
            "internal_error", status=500, message="Couldn’t reset the password. Try again."
        )
    if not reset:
        _USER_MGMT_LIMITER.release(admin, reserved)
        return respond_err("not_found", status=404, message="User not found")
    end_plays_of(target_username, by=admin)
    logger.info(
        "user.password_reset actor=%s target=%s",
        _sanitise_log_field(admin),
        _sanitise_log_field(target_username),
    )
    return respond_ok({"password": password})
