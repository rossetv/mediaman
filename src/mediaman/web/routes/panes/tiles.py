"""The tiles pane: the panel's first page, a summary of how things stand.

Everything here comes from the database and what mediaman already holds: neither Plex, an indexer
nor NZBGet is asked, so the page opens at once whatever is away. The disks and the downloads are
drawn in the browser from the feeds the top bar reads.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Iterator
from datetime import datetime
from typing import Any, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.bootstrap.validators import (
    validate_scan_day,
    validate_scan_time,
    validate_scan_timezone,
)
from mediaman.domain.ai import budget
from mediaman.domain.ai.call import get_provider, key_state
from mediaman.domain.auth.middleware import get_current_admin, resolve_page_session
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.engine.health_check import kept_json
from mediaman.domain.engine.on_fire import SILENT_KEY
from mediaman.domain.library.personal import HistoryScope, history
from mediaman.domain.library.scanner.repository.audit import AuditRow
from mediaman.domain.mail.choices import weekly_recipients
from mediaman.domain.mail.provider import missing_settings, read_mail_settings
from mediaman.domain.setup.progress import SOURCE_KEY
from mediaman.domain.setup.state import read_state
from mediaman.platform.db import get_db
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_utc
from mediaman.web.history_text import EVICTED_ACTIONS, EVICTION_DISK_ACTIONS
from mediaman.web.repository import history as history_repo
from mediaman.web.repository import tv as tv_repo
from mediaman.web.repository.avatars import avatar_urls
from mediaman.web.responses import respond_ok
from mediaman.web.routes._history_view import shown_name
from mediaman.web.routes.downloads_strip import sized_poster
from mediaman.web.routes.history import _avatars, _items
from mediaman.web.routes.panes.setup import steps_left
from mediaman.web.routes.settings.api import service_answers
from mediaman.web.routes.settings.testers import kept_answer
from mediaman.web.routes.watch.pages import engine_settings_shown

logger = logging.getLogger(__name__)

router = APIRouter()

_FACES = 5
_POSTERS = 3
_POSTER_DRAWN = 92
#: How many of people's events are read to fill the tile's lines.
_EVENTS_READ = 40
#: What a person does about a disk, said without its name: that is read from the folders.
_OF_A_DISK = {
    "eviction_allowed": "Daily limit raised",
    "eviction_resumed": "Disk to be checked again",
    "room_asked": "Titles to be removed",
}
#: What happens all day and tells nobody anything.
_ROUTINE = (
    "sec:login.",
    "sec:logout",
    "sec:session.",
    "sec:reauth.",
    "sec:settings.",
)
_SERVICES = (("plex", "Plex"), ("tmdb", "TMDB"), ("omdb", "OMDb"))
_MAIL_NAMES = {"mailgun": "Mailgun", "ses": "Amazon SES", "smtp": "SMTP"}
_AI_NAMES = {"openai": "OpenAI", "anthropic": "Claude"}
_NEEDS = {
    "plex": ("plex_url", "plex_token"),
    "tmdb": ("tmdb_read_token",),
    "omdb": ("omdb_api_key",),
}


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


def _said(
    conn: sqlite3.Connection, viewer: history_repo.Viewer, entries: list[history_repo.Entry]
) -> Iterator[tuple[str, str, str | None]]:
    """What each of *entries* says, who did it and their picture, reading nothing but the database."""
    of_disks = {
        e.id: _OF_A_DISK.get(e.action, "Eviction")
        for e in entries
        if isinstance(e, AuditRow) and e.action in (*EVICTED_ACTIONS, *EVICTION_DISK_ACTIONS)
    }
    rest = [e for e in entries if not (isinstance(e, AuditRow) and e.id in of_disks)]
    items = iter(_items(conn, viewer, rest))
    whose, avatars = history_repo.whose(conn, entries), _avatars(conn, viewer)
    for entry in entries:
        if isinstance(entry, AuditRow) and entry.id in of_disks:
            who = whose[entry.id]
            yield of_disks[entry.id], shown_name(who), avatars.get(who.name)
            continue
        item = next(items)
        line = item["line_title"]
        said = str(line) if item["is_security"] else f"{item['action_label']} {line}"
        by = cast("dict[str, str]", item["who"])
        yield said, by["name"], cast("str | None", item["avatar"])


def _events(conn: sqlite3.Connection, username: str, limit: int) -> list[dict[str, Any]]:
    """The latest things people did, those who did one thing together told in one line."""
    viewer = history_repo.viewer_for(conn, username)
    if viewer is None:
        return []
    scope: HistoryScope = "everyone" if viewer.is_admin else "own"
    told = history_repo.Filters(people_only=True, without=_ROUTINE)
    listing = history(conn, viewer, per_page=_EVENTS_READ, scope=scope, filters=told)
    lines: list[dict[str, Any]] = []
    for said, who, avatar in _said(conn, viewer, listing.entries):
        same = next((line for line in lines if line["line"] == said), None)
        if same is None:
            if len(lines) == limit:
                break
            same = {"line": said, "names": [], "faces": []}
            lines.append(same)
        if who not in same["names"]:
            same["names"].append(who)
            if len(same["faces"]) < 2:
                same["faces"].append(avatar)
    for line in lines:
        line["who"] = _names(sorted(line.pop("names"), key=str.casefold))
    return lines


def _trouble(answer: dict[str, Any] | None, name: str, noun: str = "key") -> str:
    """What is wrong by how a service last answered, or ""."""
    if answer is None or answer["ok"]:
        return ""
    if str(answer.get("error", "")).startswith("auth_failed"):
        return f"{name} refused the {noun}"
    return f"{name} isn’t answering"


def _set_up_elsewhere(conn: sqlite3.Connection, secret_key: str) -> dict[str, tuple[str, str]]:
    """The mail service and the AI in use that are set up: each with its name and what it
    signs in with."""
    found: dict[str, tuple[str, str]] = {}
    provider, values = read_mail_settings(conn, secret_key)
    if not missing_settings(provider, values):
        found["email"] = (_MAIL_NAMES[provider], "login" if provider == "smtp" else "key")
    if key_state(conn, secret_key) != "no_key":
        ai = get_provider(conn)
        found[ai] = (_AI_NAMES[ai], "key")
    return found


def _ai(conn: sqlite3.Connection, secret_key: str, now: datetime) -> dict[str, Any]:
    state = key_state(conn, secret_key)
    if state != "ok":
        return {
            "line": "No key yet" if state == "no_key" else "Key refused",
            "bad": state != "no_key",
        }
    provider = get_provider(conn)
    answer = service_answers(conn, secret_key).get(provider)
    if words := _trouble(answer, _AI_NAMES[provider]):
        refused = words.endswith("refused the key")
        return {"line": "Key refused" if refused else words, "bad": True}
    spent, cap = budget.spent(conn, now), budget.monthly_budget(conn)
    at = budget.level(conn, now)
    if at == "cap":
        return {"line": f"${cap} limit reached", "bad": True}
    line = f"{_money(spent)} of ${cap}" if cap else f"{_money(spent)} this month"
    return {"line": f"{line}, near limit" if at else line, "bad": at is not None}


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
    noun = "login" if provider == "smtp" else "key"
    answer = service_answers(conn, secret_key).get("email")
    if words := _trouble(answer, _MAIL_NAMES[provider], noun):
        return {"line": words, "bad": True}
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
    here = {key: (name, "key") for key, name in _SERVICES}
    for key, (name, noun) in (here | _set_up_elsewhere(conn, secret_key)).items():
        words = _trouble(answers.get(key), name, noun)
        if key == "plex" and silent:
            words = words or f"{name} isn’t answering"
        if words:
            return {"line": words, "bad": True, "plex_silent": silent}
    return {"line": "Everything answers", "bad": False, "plex_silent": silent}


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
            "setup_left": len(
                steps_left(read_state(conn, username, get_string_setting(conn, SOURCE_KEY) or None))
            ),
        }
    return told


def _due(conn: sqlite3.Connection, secret_key: str) -> list[str]:
    """The services set up that were not asked lately with the settings now saved."""
    ready = [
        service
        for service, needs in _NEEDS.items()
        if all(get_string_setting(conn, key, secret_key=secret_key) for key in needs)
    ]
    due = []
    for service in [*ready, *_set_up_elsewhere(conn, secret_key)]:
        kept = kept_answer(conn, service, secret_key)
        if kept is None or kept["due"]:
            due.append(service)
    return due


@router.get("/api/panel/tiles/due")
def api_due_checks(request: Request, admin: str = Depends(get_current_admin)) -> Response:
    """The services for the page to test, once its tiles are drawn."""
    due = _due(get_db(), request.app.state.config.secret_key)
    response = respond_ok({"due": due})
    response.headers["Cache-Control"] = "no-store, private"
    return response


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
