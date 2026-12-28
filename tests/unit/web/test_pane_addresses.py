"""Profile, Activity and Settings open in the panel over Watch: their addresses serve Watch,
which opens the panel and asks ``/pane/<name>`` for the fragment it draws."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.main import create_app
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.account import router as account_router
from mediaman.web.routes.history import router as history_router
from mediaman.web.routes.panes import router as panes_router
from mediaman.web.routes.settings import router as settings_router
from mediaman.web.routes.watch import pages as watch_pages
from tests.helpers.factories import insert_settings
from tests.helpers.templates import with_app_globals

_TEMPLATES = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR)))
_TEMPLATES.env.globals["asset_v"] = lambda path: "v123"
_SRC = Path(__file__).parents[3] / "src" / "mediaman"
_ORIGIN = {"origin": "http://testserver"}
_NAVIGATE = {"sec-fetch-mode": "navigate"}

_PROFILE_IDS = [
    "pic-open",
    "pic-dialog",
    "pic-save",
    "pic-error",
    "pic-kind",
    "pic-upload",
    "pic-remove",
    "pic-place",
    "pic-crop",
    "pic-zoom",
    "pic-back",
    "pic-use",
    "account-email-form",
    "account-email",
    "account-email-result",
    "account-submit-email",
    "account-open-password",
    "account-password-form",
    "account-old-password",
    "account-new-password",
    "account-submit-password",
    "account-password-live",
    "plex",
    "plex-start",
    "plex-start-stop",
    "plex-terms",
    "plex-more",
    "plex-lead",
    "plex-wait",
    "plex-open",
    "plex-cancel",
    "plex-moves",
    "plex-confirm",
    "plex-decline",
    "plex-failed",
    "plex-retry",
    "plex-retry-stop",
    "plex-read",
    "plex-unlink",
    "plex-moved",
    "plex-moved-dismiss",
    "plex-signout-note",
    "plex-error",
    "plex-status",
    "account-tvs",
    "account-sessions",
    "account-revoke-others",
    "account-revoke-why",
    "account-ai",
    "account-history",
    "account-history-more",
    "account-clear-searches",
]

# A view is left by the pane's own Up, Close and Escape, through the guard's Discard, so no view
# carries a close or cancel button of its own any more.
_PROFILE_IDS_GONE = ["pic-close", "pic-cancel", "account-cancel-email", "account-cancel-password"]

_PANES = [
    "tiles",
    "disk",
    "downloads",
    "libraries",
    "people",
    "activity",
    "ai",
    "email",
    "tvs",
    "connections",
    "profile",
    "setup",
]


class _Fragment(HTMLParser):
    """The fragment's root, its views, every id, and each form's method."""

    def __init__(self) -> None:
        super().__init__()
        self.root: dict[str, str | None] | None = None
        self.views: list[dict[str, str | None]] = []
        self.ids: list[str] = []
        self.forms: list[dict[str, str | None]] = []
        self.tags: set[str] = set()
        self.hooks: set[str] = set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if self.root is None:
            self.root = {"tag": tag, **a}
        self.tags.add(tag)
        self.hooks.update(k for k in a if k.startswith("data-hist"))
        if a.get("id"):
            self.ids.append(a["id"])
        if "you-view" in (a.get("class") or "").split():
            self.views.append(a)
        if tag == "form":
            self.forms.append(
                {"id": a.get("id"), "method": a.get("method"), "action": a.get("action")}
            )


def _fragment(html: str) -> _Fragment:
    parsed = _Fragment()
    parsed.feed(html)
    return parsed


@pytest.fixture
def app(app_factory, conn):
    return app_factory(
        account_router,
        history_router,
        settings_router,
        panes_router,
        watch_pages.router,
        conn=conn,
        state_extras={"templates": _TEMPLATES},
    )


@pytest.fixture
def admin(app, authed_client, conn) -> TestClient:
    client = authed_client(app, conn)
    client.follow_redirects = False
    return client


@pytest.fixture
def viewer(app, viewer_client, conn) -> TestClient:
    @app.middleware("http")
    async def _as_viewer(request, call_next):
        # The viewer guard puts the role on the request in the real app.
        request.state.user_role = "viewer"
        return await call_next(request)

    client = viewer_client(app, conn)
    client.follow_redirects = False
    return client


def _audit_rows(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]


_SHELL = 'id="watch-page"'


@pytest.mark.parametrize(
    "path",
    [
        "/account",
        "/account?tab=x",
        "/history",
        "/history?page=2&q=a+b&user=sam&event=42",
        "/settings",
        "/settings?pane=0",
        "/profile/security",
        "/profile/security/two-step",
        "/profile/security/codes",
        "/profile/claude",
    ],
)
def test_each_pane_address_serves_watch_in_place(admin, path):
    resp = admin.get(path)

    assert resp.status_code == 200
    assert _SHELL in resp.text


def _pane(client, name: str) -> str:
    resp = client.get(f"/pane/{name}")
    assert resp.status_code == 200, name
    return resp.text


@pytest.mark.parametrize("name", _PANES)
def test_a_pane_is_a_fragment_of_titled_views_with_no_script_of_its_own(admin, name):
    html = _pane(admin, name)

    fragment = _fragment(html)
    assert not {"html", "head", "body", "header", "main"} & fragment.tags
    assert fragment.root["tag"] == "div"
    assert fragment.views and all(v["data-title"] for v in fragment.views)
    assert html.lstrip().startswith("<div data-you-group")
    scripts = fragment.root["data-scripts"].split()
    assert len(scripts) == len(set(scripts))
    assert not re.search(r"<script(?![^>]*application/json)", html)


def test_every_id_and_hook_of_the_panes_stays_and_none_is_used_twice(admin):
    panes = {name: _fragment(_pane(admin, name)) for name in _PANES}

    assert set(_PROFILE_IDS) <= set(panes["profile"].ids)
    assert "history-data" in panes["activity"].ids
    assert {"data-hist", "data-hist-clear", "data-hist-said"} <= panes["activity"].hooks
    # The services' logos are one set of symbols, drawn alike by each pane that shows them.
    every = [i for pane in panes.values() for i in pane.ids if not i.startswith("logo-")]
    assert sorted({i for i in every if every.count(i) > 1}) == []


def test_a_view_has_no_way_out_of_its_own_and_the_pane_over_watch_has_up_and_close(admin):
    profile = _fragment(_pane(admin, "profile"))
    watch = admin.get("/").text

    assert not set(_PROFILE_IDS_GONE) & set(profile.ids)
    shell = watch[watch.index('id="you"') :]
    assert shell.count("data-you-back") == 1
    assert re.search(r'<button[^>]*class="you__close" data-you-close aria-label="Close"', shell)


def test_no_pane_id_is_one_watch_already_uses(admin):
    watch = _fragment(admin.get("/").text)
    panes = [_fragment(_pane(admin, name)) for name in _PANES]

    assert not set(watch.ids) & {i for p in panes for i in p.ids}


def test_only_a_form_with_a_real_post_target_declares_post(admin):
    forms = {name: _fragment(_pane(admin, name)).forms for name in _PANES}

    assert forms["profile"] and forms["activity"]
    assert {f["id"] for f in forms["profile"] if f["method"] == "post"} == {"account-logout"}
    for name, found in forms.items():
        assert all(f["method"] != "post" or f["action"] for f in found), name


def test_reading_any_pane_or_its_address_writes_nothing(admin, conn):
    conn.execute("DELETE FROM audit_log")
    conn.commit()
    for path in (
        "/account",
        "/pane/profile",
        "/history?q=x",
        "/pane/activity?event=1",
        "/settings",
        "/pane/tiles",
    ):
        admin.get(path)

    assert _audit_rows(conn) == 0


def test_a_viewer_is_served_watch_at_the_settings_address(viewer):
    resp = viewer.get("/settings")

    assert resp.status_code == 200
    assert _SHELL in resp.text


@pytest.mark.parametrize(
    ("path", "login"),
    [
        ("/account", "/login?next=%2Faccount"),
        ("/history?q=dune&page=2", "/login?next=%2Fhistory%3Fq%3Ddune%26page%3D2"),
        ("/settings", "/login?next=%2Fsettings"),
    ],
)
def test_someone_signed_out_is_sent_to_sign_in_and_back(app, path, login):
    resp = TestClient(app, follow_redirects=False).get(path)

    assert (resp.status_code, resp.headers["location"]) == (302, login)


@pytest.fixture
def real_app(conn):
    set_connection(conn)
    return create_app()


def test_a_flagged_admin_changes_their_password_before_any_pane(real_app, conn):
    create_user(conn, "a", "password1234", enforce_policy=False, must_change_password=True)
    client = TestClient(real_app, follow_redirects=False)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "a"))

    for path in ("/settings", "/pane/tiles", "/pane/profile", "/history"):
        assert client.get(path).headers["location"] == "/force-password-change", path


@pytest.mark.parametrize(
    ("next_page", "landing"),
    [
        ("/?you=history&h=q%3Ddune%26event%3D4", "/?you=history&h=q%3Ddune%26event%3D4"),
        ("/?you=settings/integrations/openai", "/?you=settings/integrations/openai"),
        ("/settings/integrations/plex", "/settings/integrations/plex"),
        ("/history?user=sam", "/history?user=sam"),
        ("/show/severance-9530/season-2", "/show/severance-9530/season-2"),
        ("//example.com/show/severance-9530", "/"),
        ("//example.com/?you=profile", "/"),
        ("/\\example.com/?you=profile", "/"),
    ],
)
def test_signing_in_returns_to_a_pane_address_and_never_off_the_site(
    real_app, conn, next_page, landing
):
    create_user(conn, "a", "Correct-Horse-9-battery", enforce_policy=False)
    # An admin whose setup is not finished is taken to it instead.
    insert_settings(conn, setup_finished="true")

    resp = TestClient(real_app, follow_redirects=False).post(
        "/login",
        params={"next": next_page},
        data={"username": "a", "password": "Correct-Horse-9-battery"},
        headers=_ORIGIN,
    )

    assert (resp.status_code, resp.headers["location"]) == (302, landing)


def test_the_old_watch_address_still_leads_to_the_root_with_a_pane_address(admin):
    resp = admin.get("/watch?you=history&h=q%3Ddune")

    assert (resp.status_code, resp.headers["location"]) == (301, "/?you=history&h=q%3Ddune")


def test_no_email_links_to_a_page_that_is_now_a_pane():
    mail = [
        *(_SRC / "domain/mail/newsletter/templates").glob("*.html"),
        _SRC / "domain/downloads/_notification_email.py",
    ]
    text = "".join(p.read_text(encoding="utf-8") for p in mail)

    assert not re.search(r"/(account|history|settings)\b", text)
