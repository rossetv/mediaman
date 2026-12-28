"""The tiles pane: the panel's first page, a summary of how things stand.

Everything here comes from the database and what mediaman already holds: neither Plex, an indexer
nor NZBGet is asked, so the page opens at once whatever is away. The disks and the downloads are
drawn in the browser from the feeds the top bar reads.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime
from typing import Any, cast

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.bootstrap.validators import (
    validate_scan_day,
    validate_scan_time,
    validate_scan_timezone,
)
from mediaman.domain.ai import budget
from mediaman.domain.ai.call import key_state
from mediaman.domain.auth.middleware import resolve_page_session
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.engine.health_check import kept_json
from mediaman.domain.engine.on_fire import SILENT_KEY
from mediaman.domain.library.personal import HistoryScope, history
from mediaman.domain.mail.choices import weekly_recipients
from mediaman.domain.mail.provider import missing_settings, read_mail_settings
from mediaman.domain.setup.progress import SOURCE_KEY
from mediaman.domain.setup.state import read_state
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_utc
from mediaman.web.repository import history as history_repo
from mediaman.web.repository import tv as tv_repo
from mediaman.web.repository.avatars import avatar_urls
from mediaman.web.routes.downloads_strip import sized_poster
from mediaman.web.routes.history import _items
from mediaman.web.routes.settings.api import service_answers
from mediaman.web.routes.watch.pages import engine_settings_shown

logger = logging.getLogger(__name__)

router = APIRouter()

_FACES = 5
_POSTERS = 3
_POSTER_DRAWN = 92
#: How far back the latest lines are looked for, past the routine ones.
_EVENTS_READ = 40
#: What happens all day and tells nobody anything.
_ROUTINE = (
    "sec:login.",
    "sec:logout",
    "sec:session.",
    "sec:reauth.",
    "sec:settings.",
)
_SERVICES = (("plex", "Plex"), ("tmdb", "TMDB"), ("omdb", "OMDb"))


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _money(amount: float) -> str:
    if amount < 0.005:
        return "under 1¢"
    return f"${amount:.2f}" if amount < 10 else f"${round(amount)}"


def _people(conn: sqlite3.Connection, username: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, username FROM admin_users ORDER BY username != ?, id", (username,)
    ).fetchall()
    pictures = avatar_urls(conn, [row["id"] for row in rows[:_FACES]])
    return [
        {"id": row["id"], "name": row["username"], "avatar": pictures[row["id"]]}
        for row in rows[:_FACES]
    ]


def _posters(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """The posters of the titles that came last, one for each show."""
    rows = conn.execute(
        "SELECT COALESCE(show_rating_key, plex_rating_key) AS key,"
        " COALESCE(show_title, title) AS title FROM media_items WHERE unlisted = 0"
        " ORDER BY added_at DESC LIMIT 200"
    )
    found: dict[str, str] = {}
    for row in rows:
        if len(found) == _POSTERS:
            break
        found.setdefault(row["key"], row["title"])
    return [
        {"url": sized_poster(f"/api/poster/{key}", _POSTER_DRAWN), "slug": _slug(title)}
        for key, title in found.items()
    ]


def _names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _events(conn: sqlite3.Connection, username: str, limit: int) -> list[dict[str, Any]]:
    """The latest things people did, those who did one thing together told in one line."""
    viewer = history_repo.viewer_for(conn, username)
    if viewer is None:
        return []
    scope: HistoryScope = "everyone" if viewer.is_admin else "own"
    listing = history(conn, viewer, per_page=_EVENTS_READ, scope=scope)
    lines: list[dict[str, Any]] = []
    for item in _items(conn, viewer, listing.entries):
        who = cast("dict[str, str]", item["who"])
        action = str(item["action"])
        if who["kind"] == "system" or action.startswith(_ROUTINE):
            continue
        if item["is_security"]:
            said = str(item["line_title"])
        else:
            said = f"{item['action_label']} {item['line_title']}"
        same = next((line for line in lines if line["line"] == said), None)
        if same is None:
            if len(lines) == limit:
                break
            same = {"line": said, "names": [], "faces": []}
            lines.append(same)
        if who["name"] not in same["names"]:
            same["names"].append(who["name"])
            if len(same["faces"]) < 2:
                same["faces"].append(item["avatar"])
    for line in lines:
        line["who"] = _names(sorted(line.pop("names"), key=str.casefold))
    return lines


def _ai(conn: sqlite3.Connection, secret_key: str, now: datetime) -> dict[str, Any]:
    state = key_state(conn, secret_key)
    if state != "ok":
        return {
            "line": "No key yet" if state == "no_key" else "Key refused",
            "bad": state != "no_key",
        }
    spent, cap = budget.spent(conn, now), budget.monthly_budget(conn)
    line = f"{_money(spent)} of ${cap}" if cap else f"{_money(spent)} this month"
    return {"line": line, "bad": False}


def _next_email(conn: sqlite3.Connection, now: datetime) -> str:
    from apscheduler.triggers.cron import CronTrigger

    try:
        day = validate_scan_day(get_string_setting(conn, "scan_day", default="mon"))
        hour, minute = validate_scan_time(get_string_setting(conn, "scan_time", default="09:00"))
        zone = validate_scan_timezone(get_string_setting(conn, "scan_timezone", default="UTC"))
        at = CronTrigger(
            day_of_week=day, hour=hour, minute=minute, timezone=zone
        ).get_next_fire_time(None, now)
    except ValueError:
        return "Not scheduled"
    if at is None:
        return "Not scheduled"
    return f"{at:%a} {at.day}\u00a0{at:%b}, {at:%H:%M}"


def _email(conn: sqlite3.Connection, secret_key: str, now: datetime) -> dict[str, Any]:
    provider, values = read_mail_settings(conn, secret_key)
    if missing_settings(provider, values):
        return {"line": "Not set up", "bad": False}
    if not get_string_setting(conn, "base_url"):
        return {"line": "Needs a web address", "bad": False}
    if not weekly_recipients(conn):
        return {"line": "Turned off for everyone", "bad": False}
    return {"line": _next_email(conn, now), "bad": False}


def _tvs(conn: sqlite3.Connection, username: str, *, admin: bool) -> str:
    count = len(tv_repo.every(conn) if admin else tv_repo.owned(conn, username))
    return f"{count} paired" if count else "None paired"


def _connections(conn: sqlite3.Connection, secret_key: str) -> dict[str, Any]:
    """Whether everything answered when it was last asked."""
    if not get_string_setting(conn, "plex_url"):
        return {"line": "Plex isn’t set up", "bad": False, "plex_silent": False}
    silent = "plex" in kept_json(conn, SILENT_KEY)
    answers = service_answers(conn, secret_key)
    for key, name in _SERVICES:
        answer = answers.get(key)
        refused = answer is not None and str(answer.get("error", "")).startswith("auth_failed")
        if (key == "plex" and silent) or (answer is not None and not answer["ok"]):
            words = f"{name} refused the key" if refused else f"{name} isn’t answering"
            return {"line": words, "bad": True, "plex_silent": silent}
    return {"line": "Everything answers", "bad": False, "plex_silent": silent}


def _setup_left(conn: sqlite3.Connection, username: str) -> int:
    """The steps of setup neither done nor turned away."""
    state = read_state(conn, username, get_string_setting(conn, SOURCE_KEY) or None)
    library, hidden = state["library"], state["hidden"]
    steps = [
        state["plex"]["state"] != "ok",
        not state["tmdb"],
        library["state"] == "reading" or (library["state"] == "ask" and library["open"]),
    ]
    if engine_settings_shown():
        gaps = state["progress"]["missing"]
        steps += [any(g.startswith(part) for g in gaps) for part in ("client", "indexer")]
    steps += [
        not state["email"] and "email" not in hidden,
        not state["address"] and "address" not in hidden,
        state["delete"]["state"] != "ok" and "delete" not in hidden,
    ]
    return sum(steps)


def summary(
    conn: sqlite3.Connection, secret_key: str, username: str, *, admin: bool
) -> dict[str, Any]:
    """What the tiles of *username* show: a viewer's hold only their own things."""
    pictures = avatar_urls(
        conn,
        [
            r["id"]
            for r in conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,))
        ],
    )
    told: dict[str, Any] = {
        "engine": engine_settings_shown(),
        "events": _events(conn, username, 2 if admin else 4),
        "tvs": _tvs(conn, username, admin=admin),
        "profile": {
            "name": username,
            "role": "admin" if admin else "viewer",
            "avatar": next(iter(pictures.values()), None),
        },
    }
    if admin:
        now = now_utc()
        told |= {
            "people": _people(conn, username),
            "posters": _posters(conn),
            "ai": _ai(conn, secret_key, now),
            "email": _email(conn, secret_key, now),
            "connections": _connections(conn, secret_key),
            "setup_left": _setup_left(conn, username),
        }
    return told


@router.get("/pane/tiles", response_class=HTMLResponse)
def tiles_pane(request: Request) -> Response:
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    admin = get_user_role(conn, username) == "admin"
    templates = cast(Jinja2Templates, request.app.state.templates)
    response = templates.TemplateResponse(
        request,
        "panes/_p_tiles.html",
        {
            "is_admin": admin,
            "s": summary(conn, request.app.state.config.secret_key, username, admin=admin),
        },
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response
