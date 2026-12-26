"""The mail a person is sent when a passkey is added to their account."""

from __future__ import annotations

from mediaman.domain.mail.claude_connected import mail_about_sign_in


def mail_passkey_added(username: str, *, name: str, secret_key: str) -> None:
    """Tell *username* that the passkey called *name* was added to their account."""
    mail_about_sign_in(
        username,
        what="passkey_added",
        subject="A passkey was added to your account",
        happened=f"A passkey, {name}, was added to your account",
        page="profile/security",
        secret_key=secret_key,
    )
