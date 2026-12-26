"""The Profile page holds a person's own email, password and sign-ins; Settings only points to it."""

from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.auth.email_change import start_email_change
from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.avatars import drawn
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository import avatars
from mediaman.web.routes import account
from mediaman.web.routes.account import router as account_router
from mediaman.web.routes.settings import router as settings_router
from mediaman.web.routes.users import email_change as email_change_route
from tests.helpers.factories import insert_settings
from tests.helpers.templates import with_app_globals

_TEMPLATES = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR)))


class _Page(HTMLParser):
    """Record each form's submit buttons, every id, and the forms' inputs by their id."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: dict[str, list[str]] = {}
        self._form: str | None = None
        self.ids: set[str] = set()
        self.inputs: dict[str, str | None] = {}
        self.hints: dict[str | None, dict[str, str | None]] = {}
        self.rules: dict[str | None, list[str]] = {}
        self.scripts: set[str] = set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        if tag == "li" and a.get("data-rule"):
            self.rules.setdefault(self._form, []).append(a["data-rule"])
        if tag == "input" and a.get("autocomplete") in ("username", "new-password"):
            self.hints.setdefault(self._form, {})[a["autocomplete"]] = a.get("value")
        if tag == "script" and a.get("src"):
            self.scripts.add(a["src"].split("?")[0])
        for src in (a.get("data-scripts") or "").split():
            self.scripts.add(src.split("?")[0])
        if tag == "form":
            self._form = a.get("id")
            self.forms[self._form] = []
        elif tag == "button" and self._form and a.get("type") == "submit":
            self.forms[self._form].append(a.get("id"))
        elif tag == "input" and self._form and a.get("id"):
            self.inputs[a["id"]] = a.get("value")

    def handle_endtag(self, tag):
        if tag == "form":
            self._form = None


def _parse(html: str) -> _Page:
    page = _Page()
    page.feed(html)
    return page


@pytest.fixture
def settings_html(app_factory, authed_client, conn) -> str:
    app = app_factory(settings_router, conn=conn, state_extras={"templates": _TEMPLATES})
    return authed_client(app, conn).get("/settings?pane=1").text


def test_an_admin_manages_their_email_password_and_sign_ins_on_profile(
    app_factory, authed_client, conn
):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)
    conn.execute("UPDATE admin_users SET email = 'admin@example.com'")
    conn.commit()

    page = _parse(client.get("/account?pane=1").text)

    # each form is sent with Enter by its one submit button
    assert page.forms["account-email-form"] == ["account-submit-email"]
    assert page.inputs["account-email"] == "admin@example.com"
    assert page.forms["account-password-form"] == ["account-submit-password"]
    assert {"account-old-password", "account-new-password"} <= set(page.inputs)
    assert "account-revoke-others" in page.ids


@pytest.mark.parametrize(
    ("router", "path", "form", "rules"),
    [
        (
            account_router,
            "/account?pane=1",
            "account-password-form",
            ["length", "mix", "guess", "same", "common"],
        ),
        (
            settings_router,
            "/settings?pane=1",
            "add-user-form",
            ["length", "mix", "guess", "common"],
        ),
    ],
)
def test_a_form_with_a_new_password_shows_the_rules_it_is_held_to(
    app_factory, authed_client, conn, router, path, form, rules
):
    app = app_factory(router, conn=conn, state_extras={"templates": _TEMPLATES})

    page = _parse(authed_client(app, conn).get(path).text)

    assert page.rules == {form: rules}
    assert "new-password" in page.hints[form]
    assert "/static/js/password-form.js" in page.scripts


def test_a_password_manager_is_told_whose_password_is_changed(app_factory, authed_client, conn):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})

    page = _parse(authed_client(app, conn).get("/account?pane=1").text)

    assert page.hints["account-password-form"]["username"] == "admin"


def test_the_row_says_when_the_password_was_changed_if_it_is_known(
    app_factory, authed_client, conn, monkeypatch
):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)

    def row() -> str:
        html = client.get("/account?pane=1").text
        return html.split('id="account-password-sub">', 1)[1].split("</div>", 1)[0]

    assert row() == "<span>A new one signs out your other devices and your TVs.</span>"
    changed = {"at": "2026-03-14T09:26:53+00:00", "text": "14 March 2026"}
    monkeypatch.setattr("mediaman.web.routes.account._password_changed", lambda *_args: changed)
    assert row().startswith("Changed <time")
    assert 'datetime="2026-03-14T09:26:53+00:00">14 March 2026</time>' in row()


def test_settings_keeps_the_team_and_no_second_account_form(settings_html):
    page = _parse(settings_html)

    assert page.forms["add-user-form"] == ["btn-submit-add-user"]
    # the pane carries no nav, so not even the menu's Log out form
    assert set(page.forms) == {"add-user-form"}


def test_a_new_username_can_be_no_longer_than_the_server_takes(settings_html):
    assert re.search(r'<input [^>]*id="new-username" maxlength="64"', settings_html)


def test_settings_users_links_to_profile(settings_html):
    section = settings_html.split('id="setg-users"', 1)[1].split('id="user-list"', 1)[0]

    assert 'href="/account"' in section


def test_what_the_ai_service_and_admins_get_is_in_sight_before_linking(
    app_factory, authed_client, conn
):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    html = authed_client(app, conn).get("/account?pane=1").text

    panel = html.split('data-plex-panel="unlinked"')[1].split("data-plex-panel")[0]
    in_sight = re.sub(r"<details.*?</details>", "", panel, flags=re.S)
    assert "AI service" in in_sight
    assert "Admins can see" in in_sight
    # said with the button too, which comes first
    terms = re.search(r'id="plex-start" aria-describedby="([\w-]+)"', panel)
    assert terms and "AI service" in panel.split(f'id="{terms[1]}"')[1].split("</ul>")[0]
    assert panel.count("AI service") == panel.count("Admins can see") == 1


def test_the_page_knows_how_long_this_sessions_password_is_good_for(
    app_factory, authed_client, conn
):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)
    token = client.cookies.get(HOST_SESSION_COOKIE)
    username = conn.execute("SELECT username FROM admin_users").fetchone()["username"]

    def good_for() -> int:
        found = re.search(r'data-password-good-for="(\d+)"', client.get("/account?pane=1").text)
        assert found
        return int(found[1])

    grant_recent_reauth(conn, "another-session", username)
    assert good_for() == 0
    grant_recent_reauth(conn, token, "someone-else")
    assert good_for() == 0
    grant_recent_reauth(conn, token, username, window_seconds=100)
    assert 90 <= good_for() <= 100
    grant_recent_reauth(conn, token, username, window_seconds=9000)
    assert 1790 <= good_for() <= 1800
    grant_recent_reauth(conn, token, username, window_seconds=-1)
    assert good_for() == 0


def test_what_the_plex_card_waits_for_is_announced(app_factory, authed_client, conn):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    html = authed_client(app, conn).get("/account?pane=1").text

    assert re.search(r'<p [^>]*id="plex-wait"[^>]*aria-live="polite"', html)


def test_the_page_shows_the_person_s_own_picture_and_the_ten_to_pick_from(
    app_factory, authed_client, conn
):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)
    user_id = conn.execute("SELECT id FROM admin_users").fetchone()["id"]

    def shown() -> tuple[str, str, bool]:
        html = client.get("/account?pane=1").text
        head = re.search(r'id="pic-open".*?<img src="([^"]+)"', html, re.S)
        dialog = re.search(r'<div[^>]*id="pic-dialog"[^>]*>', html)
        choice = re.search(r'data-choice="(\d*)"', dialog[0])
        assert len(re.findall(r'type="radio" name="picture"', html)) == drawn.COUNT
        assert f'data-default="{drawn.default_choice(user_id)}"' in dialog[0]
        return head[1], choice[1], "data-photo" in dialog[0]

    assert shown() == (drawn.url(drawn.default_choice(user_id)), "", False)
    avatars.set_drawn(conn, user_id, 3)
    assert shown() == (drawn.url(3), "3", False)
    avatars.set_upload(conn, user_id, "0123456789abcdef.png")
    version = avatars.get_avatar(conn, user_id).version
    assert shown() == (f"/api/avatars/{user_id}?v={version}", "", True)
    assert "0123456789ab" not in version


def test_other_peoples_plex_links_are_not_on_an_admins_profile(app_factory, authed_client, conn):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})

    assert "Linked Plex accounts" not in authed_client(app, conn).get("/account?pane=1").text


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_the_ai_part_is_there_for_everyone_and_hidden_until_the_ai_is_known_to_be(
    app_factory, authed_client, conn, role
):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)
    conn.execute("UPDATE admin_users SET role = ?", (role,))
    conn.commit()

    html = client.get("/account?pane=1").text

    assert re.search(r'<section[^>]*id="account-ai"[^>]*\bhidden>', html)
    switch = re.search(r'<button[^>]*id="account-history"[^>]*>', html).group(0)
    assert 'role="switch"' in switch and 'aria-labelledby="account-history-lbl"' in switch
    assert {"account-history-lbl", "account-clear-searches"} <= _parse(html).ids


def test_the_what_you_like_row_wears_the_sliders_the_picks_are_tuned_with(
    app_factory, authed_client, conn
):
    # One icon for What you like wherever it is offered; a thumb would say it likes a title.
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)

    html = client.get("/account?pane=1").text

    row = re.search(r'<button[^>]*id="account-row-taste".*?</button>', html, re.S).group(0)
    assert re.findall(r'<use href="([^"]+)"', row) == ["#i-sliders", "#i-chevron-right"]


@pytest.mark.parametrize(("stored", "shown"), [(1, "true"), (0, "false")])
def test_the_ask_as_i_type_switch_shows_how_the_person_left_it(
    app_factory, authed_client, conn, stored, shown
):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)
    conn.execute("UPDATE admin_users SET ai_auto_ask = ?", (stored,))
    conn.commit()

    html = client.get("/account?pane=1").text

    ai = html.split('id="account-ai"')[1].split("</section>")[0]
    switch = re.search(r'<button[^>]*id="account-auto"[^>]*>', ai).group(0)
    assert 'role="switch"' in switch and f'aria-checked="{shown}"' in switch
    assert ("on" in switch.split('class="')[1].split('"')[0].split()) is (stored == 1)
    label = re.search(r'id="account-auto-lbl">(.*?)<', ai).group(1)
    assert (label, 'aria-labelledby="account-auto-lbl"' in switch) == ("Ask AI as I type", True)


def test_the_ai_section_has_a_switch_to_show_tonight_in_search(app_factory, authed_client, conn):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    html = authed_client(app, conn).get("/account?pane=1").text

    ai = html.split('id="account-ai"')[1].split("</section>")[0]
    switch = re.search(r'<button[^>]*id="account-tonight"[^>]*>', ai).group(0)
    label = re.search(r'id="account-tonight-lbl">(.*?)<', ai).group(1)
    assert 'role="switch"' in switch and 'aria-labelledby="account-tonight-lbl"' in switch
    assert label == "Show Tonight in search"


# Each fact: the part of the fold it belongs to, and words that must all be in one line of it.
_SENT = [
    ("always", "played", "marked as watched"),
    ("always", "recent picks"),
    ("always", "suggested before", "year", "description", "reason", "choose from"),
    ("always", "picks", "titles", "played", "led to each"),
    ("always", "stars in Plex", "own", "link"),
    (
        "always",
        "in search",
        "question",
        "reads as a request",
        "sent once",
        "pause typing",
        "unless",
        "Ask AI as I type",
    ),
    ("always", "title and year", "more like"),
    ("always", "narrow", "choice", "titles it already gave"),
    ("history", "picks", "searches", "ratings", "requests", "plays went"),
    ("history", "questions", "daily phrases", "searches", "plays", "liked", "disliked"),
    ("never", "account name"),
]


def _ai_text(
    app_factory, authed_client, conn, settings_html, page
) -> tuple[str, dict[str, list[str]]]:
    """The words always in view beside the switch, and the fold's lines by its parts."""
    html = settings_html
    if page == "profile":
        app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
        html = authed_client(app, conn, username="second").get("/account?pane=1").text
    fold = "account-history-more" if page == "profile" else "setg-ai-more"
    short = re.search(
        r'id="(?:account-history|setg-ai)-sub">(.*?)</(?:p|small)>', html, re.S
    ).group(1)
    body = html.split(f'id="{fold}"')[1].split("</details>")[0]
    parts = body.split('class="fold-more-head">')[1:]
    heads = ["Always", "With", "Never"] if page == "profile" else ["Always:", "Only", "Never:"]
    assert [p.split("</p>")[0].split()[0] for p in parts] == heads
    lines = {
        name: re.findall(r"<li>(.*?)</li>", part, re.S)
        for name, part in zip(("always", "history", "never"), parts, strict=True)
    }
    return short, lines


# The profile's fold says the same facts in short lines.
_PROFILE_FOLD = [
    ("always", "played", "marked watched"),
    ("always", "same", "Plex’s own apps", "linked"),
    ("always", "Plex stars", "own the server"),
    ("always", "recent picks", "repeat"),
    ("always", "draft picks", "plays behind each"),
    ("always", "Search questions", "pause typing"),
    ("always", "Ask AI as I type off", "only on Return"),
    ("always", "more like", "year"),
    ("always", "choice", "narrow", "its answer"),
    ("history", "searches", "ratings", "requests"),
    ("history", "finished", "rewatched", "stopped"),
    ("history", "plays", "search", "daily phrases"),
]
_FACTS = {"profile": _PROFILE_FOLD, "settings": _SENT}


@pytest.mark.parametrize("page", ["profile", "settings"])
def test_each_thing_openai_is_sent_is_said_in_the_right_part_beside_its_switch(
    app_factory, authed_client, conn, settings_html, page
):
    short, lines = _ai_text(app_factory, authed_client, conn, settings_html, page)

    for part, *words in _FACTS[page]:
        assert any(all(w in line for w in words) for line in lines[part]), (part, words)
    assert lines["never"] in (["Your account name"], ["Your account name."], ["An account name."])
    # what only history sends is never said to go always
    only_history = ("searches", "ratings", "liked", "requests", "rewatched", "daily")
    assert not any(w in line for line in lines["always"] for w in only_history)
    said = " ".join([short, *(line for part in lines.values() for line in part)])
    assert said.count("Plex’s own apps") == 1


# Each of the three sentences always in view beside the settings switch, by the words it must hold.
_SHORT = [
    ("each person their own picks", "what they watch", "your key"),
    ("never", "account name"),
    ("stops the picks", "still ask in search"),
]


def test_the_three_sentences_beside_the_settings_switch_say_the_most_of_it(settings_html):
    short, _ = _ai_text(None, None, None, settings_html, "settings")

    sentences = short.split(". ")
    assert len(sentences) == 3, sentences
    for sentence, words in zip(sentences, _SHORT, strict=True):
        assert all(w in sentence for w in words), (sentence, words)


def test_each_profile_ai_row_and_each_line_of_its_fold_is_short(app_factory, authed_client, conn):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    html = authed_client(app, conn).get("/account?pane=1").text
    ai = html.split('id="account-ai"')[1].split("</section>")[0]
    _, lines = _ai_text(app_factory, authed_client, conn, None, "profile")

    for sub in ("account-history-sub", "account-auto-sub", "account-clear-sub"):
        line = re.search(rf'id="{sub}">(.*?)<', ai).group(1)
        assert line.count(".") == 1 and len(line.split()) <= 6, line
    assert "only to you" in re.search(r'id="account-clear-sub">(.*?)<', ai).group(1)
    for line in (line for part in lines.values() for line in part):
        # one line on a phone
        assert len(line) <= 45, line
    fold = ai.split('id="account-history-more"')[1].split("</details>")[0]
    note = re.search(r'id="account-clear-note">(.*?)<', fold).group(1)
    assert all(w in note for w in ("Clear", "phrases", "answers", "AI"))


def test_the_settings_switch_is_described_by_its_sentences(settings_html):
    switch = re.search(r'<span[^>]*aria-label="AI recommendations"[^>]*>', settings_html).group(0)
    assert 'aria-describedby="setg-ai-sub"' in switch


@pytest.mark.parametrize(("role", "lists"), [("admin", 2), ("viewer", 1)])
def test_only_an_admins_profile_has_a_list_of_other_peoples_tvs(
    app_factory, authed_client, conn, role, lists
):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})

    @app.middleware("http")
    async def as_role(request, call_next):
        request.state.user_role = role
        return await call_next(request)

    html = authed_client(app, conn).get("/account?pane=1").text

    # hidden until there are TVs
    assert len(re.findall(r'<section[^>]*id="account-tvs[^>]*\bhidden>', html)) == lists
    assert ('id="account-tvs-all"' in html) == (role == "admin")


@pytest.mark.parametrize(
    ("role", "ready", "says"),
    [
        ("admin", True, "Add the address you want these sent to"),
        ("admin", False, "Set it up in Settings, under Integrations"),
        ("viewer", True, "Add the address you want these sent to"),
        ("viewer", False, "Ask an admin"),
    ],
)
def test_the_email_row_says_when_mail_is_not_set_up(
    app_factory, authed_client, conn, role, ready, says
):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})

    @app.middleware("http")
    async def as_role(request, call_next):
        request.state.user_role = role
        return await call_next(request)

    if ready:
        insert_settings(conn, base_url="https://watch.example.org")
        for key in ("mailgun_domain", "mailgun_api_key", "mailgun_from_address"):
            conn.execute(
                "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, 'x', 0, 'x')",
                (key,),
            )
    conn.commit()

    html = authed_client(app, conn).get("/account?pane=1").text
    sub = re.search(r'id="account-email-sub"[^>]*>(.*?)</div>', html, re.S).group(1)

    assert says in sub
    assert ("Add the address" in sub) == ready
    assert ("Settings" in sub) == (not ready and role == "admin")
    # only an admin is sent to the Email card; a viewer is never given a link to Settings
    assert ('href="/?you=settings/integrations/email"' in sub) == (not ready and role == "admin")


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_a_viewer_s_lone_history_is_a_row_and_an_admin_s_sits_beside_settings_as_tiles(
    app_factory, authed_client, conn, role
):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})

    @app.middleware("http")
    async def as_role(request, call_next):
        request.state.user_role = role
        return await call_next(request)

    html = authed_client(app, conn).get("/account?pane=1").text
    history = re.search(r'<(?:button|a)[^>]*data-you-go="history"[^>]*>', html)
    assert history
    assert ('class="yo-row"' in history.group(0)) == (role == "viewer")
    assert ('class="yo-tile"' in history.group(0)) == (role == "admin")
    # the whole name is in reach when it is cut to two lines
    assert re.search(r'<h2 class="yo-name" title="[^"]+"', html)
    # the pane sits over a page that has its own h1
    pane = html[html.index('data-you-group="profile"') :]
    assert "<h1" not in pane


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_everyone_has_security_after_password_and_connect_claude_under_their_apps(
    app_factory, authed_client, conn, role
):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})

    @app.middleware("http")
    async def as_role(request, call_next):
        request.state.user_role = role
        return await call_next(request)

    html = authed_client(app, conn).get("/account?pane=1").text

    account_rows = html.split('id="account-row-email"')[1].split("</div>")[0]
    assert re.findall(r'data-you-go="([^"]+)"', account_rows)[-2:] == [
        "profile/password",
        "profile/security",
    ]
    apps = html.split('id="account-apps"')[1].split("</section>")[0]
    # no address to go to: only a press that starts the ten minutes opens the view
    assert re.findall(r'data-you-(?:go|from)="([^"]+)"', apps) == ["profile/claude"]
    assert "data-you-go" not in apps
    assert not re.search(r'id="account-apps"[^>]*hidden', html)
    assert ("data-admin" in apps) is (role == "admin")
    added = ["core/passkey", "core/qr", "passkey-parts", "profile-security", "profile-claude"]
    assert {f"/static/js/{name}.js" for name in added} <= _parse(html).scripts


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_everyone_reaches_downloads_from_their_profile(app_factory, authed_client, conn, role):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})

    @app.middleware("http")
    async def as_role(request, call_next):
        request.state.user_role = role
        return await call_next(request)

    html = authed_client(app, conn).get("/account?pane=1").text
    link = re.search(r'<a[^>]*href="/\?dl=1"[^>]*data-dl-open[^>]*>', html)
    assert link


def _notify_switches(html: str) -> dict[str, tuple[str, bool]]:
    found = re.findall(r'<button[^>]*data-notify="(\w+)"([^>]*)>', html)
    return {
        key: (re.search(r'aria-checked="(\w+)"', rest).group(1), " disabled" in rest)
        for key, rest in found
    }


def test_the_notification_settings_show_what_the_person_chose(app_factory, authed_client, conn):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)
    conn.execute("UPDATE admin_users SET email = 'admin@example.com', notify_weekly = 0")
    conn.commit()

    html = client.get("/account?pane=1").text

    assert 'id="notifications"' in html
    assert re.search(r'id="account-row-email".*?Notification settings.*?2 of 3 on', html, re.S)
    assert _notify_switches(html) == {
        "weekly": ("false", False),
        "ready": ("true", False),
        "updates": ("true", False),
    }


def test_the_notification_switches_are_off_and_unavailable_until_there_is_an_email(
    app_factory, authed_client, conn
):
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)
    conn.execute("UPDATE admin_users SET email = NULL")
    conn.commit()

    html = client.get("/account?pane=1").text

    assert _notify_switches(html) == dict.fromkeys(("weekly", "ready", "updates"), ("false", True))
    assert "Add an email to get these." in html
    assert re.search(r'id="account-row-email".*?Add an email', html, re.S)


def test_no_email_is_asked_for_while_no_link_could_be_mailed(
    app_factory, authed_client, conn, monkeypatch
):
    monkeypatch.setattr(account, "link_sender", lambda conn, key: (object(), ""))
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)
    conn.execute("UPDATE admin_users SET email = NULL")
    conn.commit()

    html = client.get("/account?pane=1").text

    assert "Add an email" not in html
    assert "web address" in html


def test_someone_with_an_email_is_told_it_cannot_be_changed_without_a_web_address(
    app_factory, authed_client, conn, monkeypatch
):
    monkeypatch.setattr(account, "link_sender", lambda conn, key: (object(), ""))
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)
    conn.execute("UPDATE admin_users SET email = 'amy@example.com'")
    conn.commit()

    html = client.get("/account?pane=1").text

    assert "Your email can’t be changed until mediaman has a web address." in html
    assert "No email can be saved" not in html


def test_an_address_waiting_for_its_link_is_shown_beside_the_one_in_use(
    app_factory, authed_client, conn, monkeypatch
):
    monkeypatch.setattr(email_change_route, "load_mailer", lambda conn, key: object())
    insert_settings(conn, base_url="https://media.example.com")
    app = app_factory(account_router, conn=conn, state_extras={"templates": _TEMPLATES})
    client = authed_client(app, conn)
    conn.execute("UPDATE admin_users SET email = 'was@example.com'")
    conn.commit()
    pending = re.compile(r'<div class="nt-wait" id="account-email-pending"( hidden)?>')

    assert pending.search(client.get("/account?pane=1").text).group(1) == " hidden"

    start_email_change(conn, "admin", "new@example.com")
    html = client.get("/account?pane=1").text

    assert pending.search(html).group(1) is None
    assert re.search(r'id="account-email-pending-to">new@example.com<', html)
    assert 'value="was@example.com"' in html
