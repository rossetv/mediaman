"""The JSON the Watch page embeds for its scripts must not be able to end or
comment out its <script> element, whatever is typed into the search."""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import quote

from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman
from mediaman.domain.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.dashboard import _data as dashboard_data
from mediaman.web.routes.watch import pages
from tests.helpers.factories import insert_admin_user, insert_suggestion

_TEMPLATES = Path(mediaman.__file__).parent / "web" / "templates"
_QUERY = "</script><!--<script>x & 'y'"
_ISLAND = re.compile(r'<script type="application/json" id="watch-page-data">(.*?)</script>', re.S)
# The categories of someone the search sheet knows nothing of, in the sheet's usual order.
_USUAL_ORDER = [
    "action", "comedy", "thriller", "science-fiction", "drama", "horror",
    "family", "crime", "romance", "fantasy", "animation", "documentary",
    "adventure", "kids", "mystery", "history", "war", "western",
    "music", "reality", "talk", "news", "soap", "tv-movie",
]  # fmt: skip


def test_page_data_has_no_markup_characters_and_parses_to_the_same_search(app_factory, conn):
    insert_admin_user(conn, username="viewer", role="viewer")
    app = app_factory(
        pages.router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_TEMPLATES))},
    )
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "viewer"))

    resp = client.get("/watch?q=" + quote(_QUERY, safe=""))

    assert resp.status_code == 200
    (embedded,) = _ISLAND.findall(resp.text)
    for ch in "<>&'":
        assert ch not in embedded
    assert json.loads(embedded) == {
        "is_admin": False,
        "tmdb_configured": False,
        "can_download": {"movie": False, "show": False},
        "q": _QUERY,
        "grids": {"asked": "You asked for these", "recommended": "Recommended for you"},
        "library_total": 0,
        "grid": None,
        "settings_tmdb_href": None,
        "downloading": None,
        "taste": {
            "personal": False,
            "order": _USUAL_ORDER,
            "favourites": [],
            "chips": [],
            "like": None,
        },
        "taste_invite": {"auto_open": False, "state": None},
    }


def test_picks_are_not_embedded_in_the_page_so_their_text_never_reaches_the_markup(
    app_factory, conn
):
    insert_admin_user(conn, username="admin", role="admin")
    insert_suggestion(
        conn, title="<!--<script>", description="Fish & chips</script><b>bold</b>", tmdb_id=1
    )
    conn.commit()
    app = app_factory(
        pages.router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_TEMPLATES))},
    )
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "admin"))

    resp = client.get("/watch")

    assert resp.status_code == 200
    (embedded,) = _ISLAND.findall(resp.text)
    for ch in "<>&'":
        assert ch not in embedded
    assert "<!--<script>" not in resp.text
    assert "Fish &" not in resp.text and "<b>bold</b>" not in resp.text


def test_an_admin_s_page_comes_with_its_storage_meter_drawn_and_a_viewer_s_with_none(
    app_factory, conn, monkeypatch, tmp_path
):
    monkeypatch.delenv("MEDIAMAN_DELETE_ROOTS", raising=False)
    # No media folder, whatever the machine running this has at the default path.
    monkeypatch.setattr(dashboard_data, "_get_media_path", lambda: str(tmp_path / "none"))
    insert_admin_user(conn, username="admin", role="admin")
    insert_admin_user(conn, username="viewer", role="viewer")
    conn.commit()
    app = app_factory(
        pages.router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_TEMPLATES))},
    )
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "admin"))
    meter = re.search(r'<button type="button" class="space-meter[^>]*>', client.get("/").text)
    # Its figure and marks are there from the first frame, not filled in after the page loads.
    assert meter and "aria-busy" not in meter[0] and 'aria-label="Storage"' in meter[0]

    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "viewer"))
    assert "space-meter" not in client.get("/").text
