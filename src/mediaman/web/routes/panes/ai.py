"""The AI pane, and what its top shows: the admin's own picks and this month's spending."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from starlette.responses import Response

from mediaman.domain.ai import claude
from mediaman.domain.ai import client as openai_client
from mediaman.domain.ai.budget import WARN_AT, next_month, spent, until_text
from mediaman.domain.ai.picks.personal import picks_people
from mediaman.domain.ai.picks.user_picks import PICKS_LAST, pool_picks
from mediaman.domain.ai.usage import month_usage
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.library.activity.last_active import active_people
from mediaman.domain.library.catalog import tmdb_image_url
from mediaman.platform.db import get_db
from mediaman.shared.settings_reader import ConfigDecryptError
from mediaman.shared.time import now_utc
from mediaman.web.responses import respond_ok
from mediaman.web.routes.panes._render import render_pane

router = APIRouter()

_SHOWN = 3


@router.get("/pane/ai", response_class=HTMLResponse)
def ai_pane(request: Request) -> Response:
    return render_pane(request, "ai")


@router.get("/api/panel/ai")
def api_ai_overview(request: Request, admin: str = Depends(get_current_admin)) -> Response:
    """What the settings do not hold: the admin's latest picks, the month's spending and calls,
    who the estimate counts and whether a saved key was refused."""
    conn = get_db()
    now = now_utc()
    secret_key = request.app.state.config.secret_key
    try:
        refused = {
            "openai": openai_client.key_refused(conn, secret_key),
            "anthropic": claude.key_refused(conn, secret_key),
        }
    except ConfigDecryptError:
        refused = {"openai": False, "anthropic": False}
    oldest = (now - PICKS_LAST).strftime("%Y-%m-%d")
    picks = [
        {
            "title": p["title"],
            "reason": p["reason"] or "",
            "poster": tmdb_image_url(p["poster_url"], "w342") or p["poster_url"],
        }
        for p in pool_picks(conn, admin, oldest)[:_SHOWN]
    ]
    # An empty search model that was saved means "the picks one"; one never saved, the default.
    search_row = conn.execute(
        "SELECT value FROM settings WHERE key = 'openai_search_model'"
    ).fetchone()
    response = respond_ok(
        {
            "you": admin,
            "picks": picks,
            "spent": spent(conn, now),
            "usage": month_usage(conn, now),
            "warn_at": WARN_AT,
            "resumes": until_text(next_month(now)),
            "refused": refused,
            "search_follows_picks": search_row is not None and search_row[0] == "",
            "people": conn.execute("SELECT COUNT(*) FROM admin_users").fetchone()[0],
            "active_people": len(active_people(conn, now)),
            "picks_people": len(picks_people(conn, now)),
        }
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response
