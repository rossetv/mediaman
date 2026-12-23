"""Settings' Overview offers to remove the saved Sonarr and Radarr settings wherever one is saved."""

from __future__ import annotations

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app import _TEMPLATE_DIR
from mediaman.shared import arr_move
from mediaman.web.routes.settings import router as settings_router
from tests.helpers.factories import insert_settings
from tests.helpers.templates import with_app_globals

_TEMPLATES = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR)))
_TEMPLATES.env.globals["static_v"] = "v1"

_WARNING = "Nothing is deleted yet"


@pytest.fixture
def pane(app_factory, authed_client, conn):
    app = app_factory(settings_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)
    return lambda: client.get("/settings?pane=1").text


@pytest.mark.parametrize(
    ("applying", "held", "offered", "warned"),
    [(True, False, True, True), (False, False, True, False), (False, True, True, True)],
    ids=["import-being-applied", "idle", "with-a-held-swap"],
)
def test_the_removal_is_offered_wherever_an_app_is_saved(
    pane, conn, monkeypatch, applying, held, offered, warned
):
    insert_settings(conn, radarr_url="http://radarr", radarr_api_key="k")
    monkeypatch.setattr(arr_move, "_applying", int(applying))
    if held:
        conn.execute(
            "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id,"
            " step, download_id, pressed_at, updated_at) VALUES ('1', 'u', 'A Film', '1',"
            " 'radarr', 1, 'downloading', 'D1', '2026-01-01', '2026-01-01')"
        )
    conn.commit()

    html = pane()

    assert ("data-arr-forget" in html) is offered
    assert ("data-arr-held" in html or _WARNING in html) is warned


def test_with_no_app_saved_nothing_about_them_is_shown(pane):
    assert "data-arr-forget" not in pane()
