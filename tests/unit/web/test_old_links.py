"""Every address mediaman has had for settings and its neighbours, the ones its emails carried
among them, still opens the page that holds that content, signed out and in."""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.auth.return_path import safe_return_path
from mediaman.web.routes.account import router as account_router
from mediaman.web.routes.auth import router as auth_router
from mediaman.web.routes.downloads import router as downloads_router
from mediaman.web.routes.history import router as history_router
from mediaman.web.routes.settings import router as settings_router
from mediaman.web.routes.watch import pages as watch_pages
from tests.helpers.node_batch import run_harness
from tests.helpers.templates import with_app_globals

_TEMPLATES = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR)))
_TEMPLATES.env.globals["asset_v"] = lambda path: "v123"
_you = partial(run_harness, Path(__file__).parent / "js" / "watch_you_harness.js", timeout=60)

# The old places of Settings, and where each one's content is now.
_MOVED = {
    "settings/overview": "settings",
    "settings/overview/plex": "settings/setup/plex",
    "settings/overview/email": "settings/setup/email",
    "settings/general": "settings/connections",
    "settings/integrations": "settings/connections",
    "settings/integrations/plex": "settings/connections/plex",
    "settings/integrations/tmdb": "settings/connections/tmdb",
    "settings/integrations/omdb": "settings/connections/omdb",
    "settings/integrations/email": "settings/email",
    "settings/integrations/ai": "settings/ai",
    "settings/newsletter": "settings/email",
    "settings/files": "settings/libraries",
    "settings/files/paths": "settings/libraries/paths",
    "settings/files/choose": "settings/libraries/choose",
    "settings/files/not-taken": "settings/libraries/not-taken",
    "settings/cleanup": "storage",
    "settings/indexers": "downloads",
    "settings/downloading": "downloads",
    "settings/downloading/indexer-new": "downloads/indexer-new",
    "settings/downloading/indexer-3": "downloads/indexer-3",
    "settings/downloading/order": "downloads/order",
    "settings/downloading/nzbget": "downloads/nzbget",
    "settings/downloading/library-movie": "downloads/library-movie",
    "settings/downloading/library-tv": "downloads/library-tv",
    "settings/downloading/library-anime": "downloads/library-anime",
    "settings/tvs": "tvs",
}

_PLACES = [
    "settings",
    "storage",
    "storage/reclaimable",
    "storage/evicted",
    "storage/films",
    "storage/tv",
    "storage/anime",
    "storage/other",
    "downloads",
    "downloads/copies/movie-5",
    "downloads/indexer-3",
    "downloads/indexer-new",
    "downloads/order",
    "downloads/nzbget",
    "downloads/library-movie",
    "downloads/library-tv",
    "downloads/library-anime",
    "settings/libraries",
    "settings/libraries/choose",
    "settings/libraries/paths",
    "settings/libraries/not-taken",
    "settings/users",
    "settings/users/3",
    "history",
    "settings/ai",
    "settings/email",
    "settings/email/letter",
    "tvs",
    "tvs/pair",
    "settings/connections",
    "settings/connections/plex",
    "settings/connections/tmdb",
    "settings/connections/omdb",
    "profile",
    "profile/notifications",
    "profile/security",
    "profile/devices",
    "settings/setup",
    "settings/setup/plex",
]

# What emails have linked to, each as the address inside its sign-in link.
_MAILED = {
    "/?you=settings/downloading": "downloads",
    "/?you=settings/downloading/indexer-3": "downloads/indexer-3",
    "/?you=settings/downloading/nzbget": "downloads/nzbget",
    "/?you=settings/downloading/library-tv": "downloads/library-tv",
    "/?you=settings/indexers": "downloads",
    "/?you=settings/integrations/ai": "settings/ai",
    "/?you=settings/integrations/plex": "settings/connections/plex",
    "/?you=settings/connections/plex": "settings/connections/plex",
    "/?you=settings/ai": "settings/ai",
    "/?you=profile": "profile",
    "/?you=profile/security": "profile/security",
    "/?you=profile/devices": "profile/devices",
    "/?you=profile/notifications": "profile/notifications",
    "/account?you=profile/notifications": "profile/notifications",
    "/?you=downloads": "downloads",
    "/?you=downloads/indexer-3": "downloads/indexer-3",
    "/?you=downloads/nzbget": "downloads/nzbget",
    "/?you=downloads/library-movie": "downloads/library-movie",
}

# What only the browser sees: nothing after a # reaches the server.
_HASHES = {
    "/settings#setg-general": "settings/connections",
    "/settings#setg-files": "settings/libraries",
    "/settings#setg-newsletter": "settings/email",
    "/settings#setg-cleanup": "storage",
    "/settings#setg-downloading": "downloads",
    "/settings#intg-plex": "settings/connections/plex",
    "/settings#intg-email": "settings/email",
    "/settings#intg-ai": "settings/ai",
    "/#storage": "storage",
    "/#storage-reclaimable": "storage/reclaimable",
    "/#storage-evicted": "storage/evicted",
}

_PATHS = {
    **{f"/{old}": new for old, new in _MOVED.items()},
    **{f"/?you={old}": new for old, new in _MOVED.items()},
    **{f"/{place}": place for place in _PLACES},
    **{f"/?you={place}": place for place in _PLACES},
    **_MAILED,
    "/?dl=1": "downloads",
    "/account": "profile",
}


@pytest.fixture
def app(app_factory, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    return app_factory(
        auth_router,
        account_router,
        history_router,
        downloads_router,
        settings_router,
        watch_pages.router,
        conn=conn,
        state_extras={"templates": _TEMPLATES},
    )


def test_every_address_opens_where_its_content_is_now() -> None:
    wanted = {**_PATHS, **_HASHES}

    out = _you("movedAddresses", json.dumps(list(wanted)))

    assert out == {old: f"/{new}" for old, new in wanted.items()}


def test_signed_out_every_address_is_kept_through_sign_in(app, conn, authed_client):
    authed_client(app, conn)  # an account exists; its session is not carried below
    client = TestClient(app, follow_redirects=False)
    lost = {}
    for address in _PATHS:
        to = client.get(address).headers.get("location", "")
        kept = parse_qs(urlsplit(to).query).get("next", [""])[0]
        if urlsplit(to).path != "/login" or safe_return_path(kept) != address:
            lost[address] = to

    assert lost == {}


def test_signed_in_every_address_serves_the_page(app, conn, authed_client):
    client = authed_client(app, conn)
    client.follow_redirects = False
    broken = {}
    for address in _PATHS:
        answer = client.get(address)
        if answer.status_code != 200 or 'id="watch-page"' not in answer.text:
            broken[address] = answer.status_code

    assert broken == {}


def test_signed_in_a_link_from_an_email_goes_straight_to_its_page(app, conn, authed_client):
    client = authed_client(app, conn)
    client.follow_redirects = False
    for address in _MAILED:
        answer = client.get(f"/login?next={quote(address, safe='')}")

        assert (answer.status_code, answer.headers["location"]) == (302, address)
