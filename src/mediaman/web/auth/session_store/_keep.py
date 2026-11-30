"""The Keep me signed in setting: where a kept sign-in works, or whether it is offered at all.

``anywhere`` (the default) keeps a sign-in on any network; ``same_network`` keeps its length
but binds it to its network like any other; ``off`` offers no box, and a sign-in kept before
it was turned off lasts no longer than any other.
"""

from __future__ import annotations

import sqlite3

from mediaman.services.infra.settings_reader import get_setting

KEEP_SETTING = "keep_signed_in"
KEEP_CHOICES = ("anywhere", "same_network", "off")


def keep_signed_in(conn: sqlite3.Connection) -> str:
    """The admin's choice for Keep me signed in, one of `KEEP_CHOICES`."""
    value = get_setting(conn, KEEP_SETTING, default="anywhere")
    return value if isinstance(value, str) and value in KEEP_CHOICES else "anywhere"
