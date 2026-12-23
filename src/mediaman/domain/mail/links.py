"""The links every mail to a person ends with, each "" when the site has no web address."""

from __future__ import annotations

from urllib.parse import quote

from mediaman.platform.crypto import UnsubscribeKind, generate_unsubscribe_token


def site_of(base_url: str) -> str:
    """The site's address with no trailing slash, or "" when it is not a web address."""
    site = base_url.strip().rstrip("/")
    return site if site.lower().startswith(("http://", "https://")) else ""


def signed_in_url(base_url: str, pane: str) -> str:
    """The person's own *pane* of their profile, through sign-in when they are out."""
    site = site_of(base_url)
    return f"{site}/login?next={quote('/?you=profile/' + pane, safe='')}" if site else ""


def settings_url(base_url: str) -> str:
    return signed_in_url(base_url, "notifications")


def stop_url(email: str, what: UnsubscribeKind, base_url: str, secret_key: str) -> str:
    """The page that stops the mails of *what* to *email*. The address is inside the signed
    token, never a query parameter in server logs."""
    site = site_of(base_url)
    if not site:
        return ""
    token = generate_unsubscribe_token(email=email, what=what, secret_key=secret_key)
    return f"{site}/unsubscribe?token={quote(token, safe='')}"
