"""Profile, History and Settings open as panes over Watch: their addresses serve Watch, which
opens the pane, and with ``pane=1`` they answer the pane's fragment."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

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
    "account-tvs-all",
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

_SETTINGS_IDS = [
    "setg-bootstrap",
    "setg-savebar",
    "save-status",
    "btn-discard",
    "btn-save",
    "setg-overview",
    "setg-email",
    "setg-connections",
    "setg-libraries",
    "setg-cleanup",
    "setg-tvs",
    "setg-newsletter",
    "setg-users",
    "ov-disks",
    "ov-now",
    "ov-status",
    "base_url",
    "scan_day",
    "scan_time",
    "scan_timezone",
    "btn-sync-library",
    "library_sync_interval",
    "suggestions_enabled",
    "setg-ai-sub",
    "setg-ai-need",
    "setg-ai-more",
    "lib-pill-count",
    "plex-library-pills",
    "disk-threshold-rows",
    "eviction_mode",
    "keep_free_gb",
    "daily_limit_gb",
    "daily_limit_on",
    "evict_only_recoverable",
    "set-disks",
    "intg-plex",
    "intg-email",
    "intg-ai",
    "intg-tmdb",
    "intg-omdb",
    "plex_url",
    "plex_token",
    "mail_provider",
    "mailgun_domain",
    "mailgun_from_address",
    "mailgun_api_key",
    "ses_region",
    "ses_from_address",
    "ses_access_key_id",
    "ses_secret_access_key",
    "smtp_host",
    "smtp_port",
    "smtp_security",
    "smtp_from_address",
    "smtp_username",
    "smtp_password",
    "openai_api_key",
    "openai_model",
    "ai_questions_per_day",
    "ai_everyone_per_day",
    "tmdb_read_token",
    "omdb_api_key",
    "tv-list-wrap",
    "btn-send-newsletter",
    "newsletter-send-panel",
    "newsletter-recipient-list",
    "newsletter-base-note",
    "btn-confirm-newsletter",
    "newsletter-send-status",
    "btn-add-user",
    "add-user-form",
    "new-username",
    "new-user-role",
    "new-user-password",
    "add-user-live",
    "user-list",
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


@pytest.mark.parametrize("path", ["/account?pane=1", "/history?pane=1&q=dune", "/settings?pane=1"])
def test_a_fragment_opened_as_a_page_serves_watch(admin, path):
    resp = admin.get(path, headers=_NAVIGATE)

    assert resp.status_code == 200
    assert _SHELL in resp.text


@pytest.mark.parametrize(
    ("path", "group", "views"),
    [
        (
            "/account?pane=1",
            "profile",
            [
                "profile",
                "profile/audio",
                "profile/subtitles",
                "profile/subtitles/language",
                "profile/picture",
                "profile/notifications",
                "profile/password",
                "profile/security",
                "profile/security/two-step",
                "profile/security/codes",
                "profile/claude",
                "profile/plex",
                "profile/devices",
            ],
        ),
        ("/history?pane=1", "history", ["history"]),
        ("/settings?pane=1", "settings", ["settings"]),
    ],
)
def test_pane_1_answers_a_fragment_of_views_that_no_one_stores(admin, path, group, views):
    resp = admin.get(path, headers={"sec-fetch-mode": "cors"})

    assert resp.status_code == 200
    assert "no-store" in resp.headers["cache-control"]
    fragment = _fragment(resp.text)
    assert not {"html", "head", "body", "nav", "header", "main"} & fragment.tags
    assert fragment.root["tag"] == "div"
    assert fragment.root["data-you-group"] == group
    assert [v["data-view"] for v in fragment.views] == views
    assert all(v["data-title"] for v in fragment.views)
    assert resp.text.lstrip().startswith("<div data-you-group")


def test_a_fragment_names_its_assets_by_their_digest_and_carries_no_script_tag(admin):
    for path in ("/account?pane=1", "/history?pane=1", "/settings?pane=1"):
        html = admin.get(path).text
        root = _fragment(html).root
        scripts = root["data-scripts"].split()
        assert scripts and all(re.fullmatch(r"/static/js/[\w/-]+\.js\?v=v123", s) for s in scripts)
        assert all(
            re.fullmatch(r"/static/css/\w+\.css\?v=v123", s) for s in root["data-styles"].split()
        )
        assert len(scripts) == len(set(scripts))
        assert not re.search(r"<script(?![^>]*application/json)", html)


def test_settings_loads_its_modules_after_the_helpers_and_its_bootstrap_last():
    html = _TEMPLATES.env.get_template("panes/_settings.html").render(
        settings={},
        plex_libraries_selected=[],
        timezones=[],
        username="a",
        request=SimpleNamespace(base_url="http://mm.local/"),
    )
    scripts = [s.split("?")[0] for s in _fragment(html).root["data-scripts"].split()]

    # core/reauth.js comes with the admin's Watch bundle, which is loaded before this pane opens.
    assert "/static/js/core/reauth.js" not in scripts
    assert scripts.index("/static/js/settings/savebar.js") < scripts.index(
        "/static/js/settings/general.js"
    )
    assert scripts[-1] == "/static/js/settings.js"


def test_every_id_and_hook_of_the_three_panes_stays_and_none_is_used_twice(admin):
    profile = _fragment(admin.get("/account?pane=1").text)
    history = _fragment(admin.get("/history?pane=1").text)
    settings = _fragment(admin.get("/settings?pane=1").text)

    assert set(_PROFILE_IDS) <= set(profile.ids)
    assert set(_SETTINGS_IDS) <= set(settings.ids)
    assert "history-data" in history.ids
    assert {"data-hist", "data-hist-clear", "data-hist-said"} <= history.hooks
    every = profile.ids + history.ids + settings.ids
    assert len(every) == len(set(every))


def test_a_view_has_no_way_out_of_its_own_and_the_pane_over_watch_has_up_and_close(admin):
    profile = _fragment(admin.get("/account?pane=1").text)
    watch = admin.get("/").text

    assert not set(_PROFILE_IDS_GONE) & set(profile.ids)
    shell = watch[watch.index('id="you"') :]
    assert shell.count("data-you-back") == 1
    assert re.search(r'<button[^>]*class="you__close" data-you-close aria-label="Close"', shell)


def test_no_pane_id_is_one_watch_already_uses(admin):
    watch = _fragment(admin.get("/").text)
    panes = [
        _fragment(admin.get(p).text)
        for p in ("/account?pane=1", "/history?pane=1", "/settings?pane=1")
    ]

    assert not set(watch.ids) & {i for p in panes for i in p.ids}


def test_only_a_form_with_a_real_post_target_declares_post(admin):
    for path in ("/account?pane=1", "/history?pane=1", "/settings?pane=1"):
        forms = _fragment(admin.get(path).text).forms
        assert forms, path
        assert all(f["method"] != "post" or f["action"] for f in forms), path
    profile = _fragment(admin.get("/account?pane=1").text).forms
    posted = {f["id"] for f in profile if f["method"] == "post"}
    assert posted == {"account-logout"}
    history = _fragment(admin.get("/history?pane=1").text).forms
    settings = _fragment(admin.get("/settings?pane=1").text).forms
    assert not [f for f in history + settings if f["method"] == "post"]


def test_reading_any_pane_or_its_address_writes_nothing(admin, conn):
    conn.execute("DELETE FROM audit_log")
    conn.commit()
    for path in (
        "/account",
        "/account?pane=1",
        "/history?q=x",
        "/history?pane=1&event=1",
        "/settings",
        "/settings?pane=1",
    ):
        admin.get(path)

    assert _audit_rows(conn) == 0


def test_a_viewer_is_served_watch_at_the_settings_address(viewer):
    resp = viewer.get("/settings")

    assert resp.status_code == 200
    assert _SHELL in resp.text


@pytest.mark.parametrize("path", ["/settings?pane=1", "/settings?pane=1&x=1"])
def test_a_viewer_asking_for_the_settings_fragment_is_sent_to_watch(viewer, path):
    resp = viewer.get(path)

    assert (resp.status_code, resp.headers["location"]) == (303, "/")


def test_a_viewer_gets_their_own_profile_and_history_fragments(viewer):
    profile = viewer.get("/account?pane=1")
    history = viewer.get("/history?pane=1")

    assert profile.status_code == history.status_code == 200
    assert "account-tvs-all" not in _fragment(profile.text).ids
    assert 'class="hx is-mine"' in history.text


@pytest.mark.parametrize(
    ("path", "login"),
    [
        ("/account", "/login?next=%2Faccount"),
        ("/history?q=dune&page=2", "/login?next=%2Fhistory%3Fq%3Ddune%26page%3D2"),
        ("/settings?pane=1", "/login?next=%2Fsettings%3Fpane%3D1"),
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

    for path in ("/settings", "/settings?pane=1", "/account?pane=1", "/history"):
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
