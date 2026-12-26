"""The pages of paired TVs: the TV's own, which is anyone's, and the one a person enters its code on."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.app import _TEMPLATE_DIR
from mediaman.web.routes.tv_page import router
from tests.helpers.assets import loaded_files

_TEMPLATES = Jinja2Templates(directory=str(_TEMPLATE_DIR))


@pytest.fixture
def app(app_factory, conn):
    return app_factory(router, conn=conn, state_extras={"templates": _TEMPLATES})


def _set_base(conn, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('base_url', ?, 0, '2026-01-01')",
        (value,),
    )
    conn.commit()


def test_the_tvs_page_is_the_same_signed_in_or_out_and_names_nobody(app, conn, viewer_client):
    _set_base(conn, "https://mediaman.example/")
    out = TestClient(app).get("/tv")
    signed_in = viewer_client(app, conn).get("/tv")
    assert out.status_code == 200
    assert out.text == signed_in.text
    assert 'data-base="https://mediaman.example"' in out.text


@pytest.mark.parametrize("base", ["", "javascript:alert(1)", "http://[", "https://", "ftp://x"])
def test_a_base_url_that_is_no_page_is_not_given_to_the_tv(app, conn, base):
    _set_base(conn, base)
    page = TestClient(app).get("/tv")
    assert page.status_code == 200
    assert 'data-base=""' in page.text


@pytest.mark.parametrize(
    "base",
    [
        "http://192.168.1.10:8282",
        "http://10.0.0.7",
        "http://127.0.0.1:8282",
        "http://169.254.1.1",
        "http://100.64.0.1",
        "http://[fd00::1]:8282",
        "http://[::ffff:192.168.1.10]",
        "http://0.0.0.0:8282",
        "http://localhost:8282",
        "http://nas:8282",
        "http://nas.local",
        "http://media.home.arpa.",
        "http://media.internal",
        "https://media.lan",
    ],
)
def test_an_address_inside_the_home_is_told_to_nobody_signed_out(app, conn, base):
    _set_base(conn, base)
    page = TestClient(app).get("/tv")
    assert 'data-base=""' in page.text


def test_only_the_address_is_told_and_no_name_password_or_query_in_it(app, conn):
    _set_base(conn, "https://amy:secret@mediaman.example:8443/watch?key=1#x")
    assert 'data-base="https://mediaman.example:8443/watch"' in TestClient(app).get("/tv").text


def test_a_signed_in_person_is_told_the_home_address_to_open_on_the_tv(app, conn, viewer_client):
    _set_base(conn, "http://192.168.1.10:8282")
    assert "<b>192.168.1.10:8282/tv</b>" in viewer_client(app, conn).get("/pair").text


def test_the_tvs_page_loads_nothing_but_its_own_files(app):
    page = TestClient(app).get("/tv").text
    assert "https://" not in page
    # The page itself, then the TV app over it, its shell first.
    app_files = [
        "api",
        "focus",
        "shell",
        "rows",
        "home",
        "title",
        "person",
        "search",
        "keyboard",
        "tracks",
        "adapt",
        "people",
        "settings",
    ]
    files = loaded_files(page)
    # The words the site says of a title, which its screen says too, come before that screen.
    loads = [f"js/tv/{name}.js" for name in app_files]
    loads[loads.index("js/tv/title.js") : 0] = [
        "js/downloads/say.js",
        "js/title/words.js",
    ]
    assert [f for f in files if f.endswith(".js")] == [
        "js/core/reach.js",
        "js/core/qr.js",
        "js/tv.js",
        *loads,
    ]
    assert page.count("<script") == 1
    assert page.count("<link") == 5
    assert all(
        href.startswith("/static/") for href in re.findall(r'<link [^>]*href="([^"]+)', page)
    )


def test_a_code_is_entered_signed_in_and_a_viewer_may(app, conn, viewer_client):
    signed_out = TestClient(app).get("/pair", follow_redirects=False)
    assert (signed_out.status_code, signed_out.headers["location"]) == (302, "/login?next=%2Fpair")
    page = viewer_client(app, conn).get("/pair")
    assert page.status_code == 200
    assert "testserver/tv" in page.text


def test_the_address_to_open_on_the_tv_follows_the_base_url(app, conn, viewer_client):
    _set_base(conn, "https://mediaman.example")
    assert "<b>mediaman.example/tv</b>" in viewer_client(app, conn).get("/pair").text


def test_the_tvs_page_names_every_icon_the_other_pages_name(app):
    def icons(html: str) -> set[str]:
        found = re.findall(r'<link rel="(?:icon|apple-touch-icon)"[^>]* href="([^"?]+)', html)
        return set(found)

    base = (Path(_TEMPLATE_DIR) / "base.html").read_text()

    assert len(icons(base)) == 4
    assert icons(TestClient(app).get("/tv").text) == icons(base)
