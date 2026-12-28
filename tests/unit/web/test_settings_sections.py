"""The server side of the settings page: what it offers, checks and refuses."""

from __future__ import annotations

import re
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.auth.reauth import grant_recent_reauth, revoke_reauth
from mediaman.platform.rate_limit import limiters
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.settings import router, testers
from tests.helpers.factories import insert_settings
from tests.helpers.templates import with_app_globals


@pytest.fixture
def client(app_factory, authed_client, conn, templates_stub):
    app = app_factory(router, conn=conn, state_extras={"templates": templates_stub})
    return authed_client(app, conn, with_reauth=True)


class _Selects(HTMLParser):
    """Each select's options, by its id: value, label and whether it is the chosen one."""

    def __init__(self) -> None:
        super().__init__()
        self.selects: dict[str, list[tuple[str, str, bool]]] = {}
        self._select = ""
        self._option: tuple[str, bool] | None = None
        self._text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if tag == "select":
            self._select = given.get("id") or ""
            self.selects[self._select] = []
        elif tag == "option":
            self._option, self._text = (given.get("value") or "", "selected" in given), ""

    def handle_data(self, data: str) -> None:
        self._text += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "option" and self._option:
            value, chosen = self._option
            label = re.sub(r"\s+", " ", self._text).strip()
            self.selects[self._select].append((value, label, chosen))
            self._option = None


def _general(client) -> dict[str, list[tuple[str, str, bool]]]:
    """The choices of the sections a setting each is in, drawn from what the page is given."""
    context = client.get("/settings?pane=1").json()
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    parser = _Selects()
    for name in ("email", "libraries", "connections"):
        parser.feed(env.get_template(f"settings/_sec_{name}.html").render(**context))
    return parser.selects


def _chosen(options: list[tuple[str, str, bool]]) -> list[tuple[str, str]]:
    return [(value, label) for value, label, chosen in options if chosen]


def test_the_web_address_says_that_passkeys_belong_to_it(client) -> None:
    context = client.get("/settings?pane=1").json()
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    page = env.get_template("settings/_sec_connections.html").render(**context)
    assert (
        "Passkeys belong to this address. If it changes, admins need a recovery code to get in,"
        " and a new passkey."
    ) in page


def test_a_stored_value_outside_the_list_is_the_one_that_shows(client, conn) -> None:
    insert_settings(
        conn, scan_day="mon,thu", scan_timezone="US/Eastern", library_sync_interval="45"
    )
    selects = _general(client)
    assert _chosen(selects["scan_day"]) == [("mon,thu", "Mon, Thu")]
    assert _chosen(selects["scan_timezone"]) == [("US/Eastern", "US/Eastern")]
    assert _chosen(selects["library_sync_interval"]) == [("45", "Every 45 minutes")]
    # every other choice is still there
    assert {"mon", "sun"} <= {value for value, _, _ in selects["scan_day"]}


def test_a_stored_value_in_the_list_is_offered_once(client, conn) -> None:
    insert_settings(conn, scan_day="Wed", scan_timezone="Asia/Kolkata", library_sync_interval="60")
    selects = _general(client)
    assert _chosen(selects["scan_day"]) == [("wed", "Wednesday")]
    assert _chosen(selects["scan_timezone"]) == [("Asia/Kolkata", "Asia/Kolkata")]
    assert _chosen(selects["library_sync_interval"]) == [("60", "Every hour")]
    assert len(selects["scan_day"]) == 7
    for options in selects.values():
        values = [value for value, _, _ in options]
        assert len(values) == len(set(values))


def test_a_day_or_zone_nothing_can_read_shows_as_it_is_stored(client, conn) -> None:
    insert_settings(conn, scan_day="moon", scan_timezone="Nowhere/<b>")
    selects = _general(client)
    assert _chosen(selects["scan_day"]) == [("moon", "moon")]
    assert _chosen(selects["scan_timezone"]) == [("Nowhere/<b>", "Nowhere/<b>")]


def test_every_region_of_the_world_has_its_time_zones(client) -> None:
    zones = {value for value, _, _ in _general(client)["scan_timezone"]}
    assert {"UTC", "Asia/Kolkata", "America/Sao_Paulo", "Africa/Lagos", "Pacific/Auckland"} <= zones
    assert len(zones) > 300


def test_automatic_checks_leave_the_test_button_its_own_budget(client) -> None:
    for _ in range(20):
        assert client.post("/api/settings/test/openai?auto=1").status_code == 200
    assert client.post("/api/settings/test/openai").status_code == 200


def test_the_test_button_keeps_its_limit_beside_automatic_checks(client) -> None:
    for _ in range(10):
        assert client.post("/api/settings/test/openai").status_code == 200
    assert client.post("/api/settings/test/openai").status_code == 429
    assert client.post("/api/settings/test/openai?auto=1").status_code == 200


def test_automatic_checks_are_limited_too(client, monkeypatch) -> None:
    monkeypatch.setattr(testers, "_FAILED_DUE", timedelta(0))
    codes = [client.post("/api/settings/test/openai?auto=1").status_code for _ in range(50)]
    assert codes[-1] == 429


def test_a_test_or_save_over_its_limit_says_how_long_to_wait(client) -> None:
    for _ in range(11):
        test = client.post("/api/settings/test/openai")
    for _ in range(21):
        save = client.put("/api/settings", json={"scan_time": "10:00"})
    for refused in (test, save):
        assert refused.status_code == 429
        assert re.search(r"Try again in \d+ (second|minute)s?\.$", refused.json()["message"])


_SENSITIVE = {"openai_api_key": "a-key"}


def _unticketed_save(client, conn) -> tuple[int, str]:
    revoke_reauth(conn, client.cookies[HOST_SESSION_COOKIE])
    resp = client.put("/api/settings", json=_SENSITIVE)
    return resp.status_code, resp.json()["error"]


def test_a_save_that_asks_for_the_password_first_takes_one_try(client, conn, monkeypatch) -> None:
    monkeypatch.setattr(SETTINGS_WRITE_LIMITER, "_max_attempts", 3)
    for _ in range(3):
        assert _unticketed_save(client, conn) == (403, "reauth_required")
        grant_recent_reauth(conn, client.cookies[HOST_SESSION_COOKIE], "admin")
        assert client.put("/api/settings", json=_SENSITIVE).status_code == 200
    # the saves themselves are still counted, and no ticket is asked for once they are used up
    assert client.put("/api/settings", json=_SENSITIVE).status_code == 429
    assert _unticketed_save(client, conn) == (429, "too_many_requests")


def test_saves_without_a_password_check_have_a_limit_of_their_own(client, conn) -> None:
    answers = [_unticketed_save(client, conn) for _ in range(31)]
    assert answers[:30] == [(403, "reauth_required")] * 30
    assert answers[30] == (429, "too_many_requests")
    assert client.put("/api/settings", json={"scan_time": "10:00"}).status_code == 200


def test_many_saves_without_a_password_check_shut_nobody_out_for_the_day(
    client, conn, monkeypatch
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(limiters.time, "monotonic", lambda: clock[0])
    for _ in range(200):
        clock[0] += 3
        assert _unticketed_save(client, conn) == (403, "reauth_required")
    clock[0] += 60
    assert _unticketed_save(client, conn) == (403, "reauth_required")
    grant_recent_reauth(conn, client.cookies[HOST_SESSION_COOKIE], "admin")
    assert client.put("/api/settings", json=_SENSITIVE).status_code == 200


def test_saves_with_a_refused_address_count(client, conn) -> None:
    grant_recent_reauth(conn, client.cookies[HOST_SESSION_COOKIE], "admin")
    body = {"json": {"plex_url": "http://169.254.169.254/"}}
    answers = [client.put("/api/settings", **body).status_code for _ in range(21)]
    assert answers == [400] * 20 + [429]


def test_a_folder_the_page_may_not_read_is_not_called_missing(
    client, tmp_path, monkeypatch
) -> None:
    root = tmp_path.resolve() / "root"
    real = root / "real"
    real.mkdir(parents=True)
    (root / "link").symlink_to(real)
    outside = tmp_path.resolve() / "outside"
    outside.mkdir()
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))

    def answer(path) -> tuple[int, str]:
        resp = client.get("/api/settings/disk-usage", params={"path": str(path)})
        return resp.status_code, resp.json().get("error", "")

    assert answer(real) == (200, "")
    assert answer(root / "gone") == (404, "not_found")
    hidden = (403, "not_allowed")
    assert answer(root / "link") == hidden
    # nothing outside is told from what is not there at all
    assert answer(outside) == answer(outside / "gone") == hidden


def test_a_disk_that_cannot_be_read_says_so_in_a_sentence(client, monkeypatch) -> None:
    def broken(_path):
        raise PermissionError

    monkeypatch.setattr("mediaman.web.routes.settings.api.shutil.disk_usage", broken)
    body = client.get("/api/settings/disk-usage?path=/media/movies").json()
    assert body["error"] == "fetch_failed"
    assert body["message"].endswith(".")


def test_a_secret_of_spaces_alone_never_replaces_the_stored_one(client, conn) -> None:
    assert client.put("/api/settings", json={"openai_api_key": "a-key"}).status_code == 200
    stored = conn.execute("SELECT value FROM settings WHERE key='openai_api_key'").fetchone()[0]
    assert client.put("/api/settings", json={"openai_api_key": "   "}).status_code == 422
    now = conn.execute("SELECT value FROM settings WHERE key='openai_api_key'").fetchone()[0]
    assert now == stored


@pytest.mark.parametrize(
    ("key", "label"),
    [
        ("plex_url", "Plex URL"),
    ],
)
def test_a_refused_address_is_named_as_the_page_names_it(client, monkeypatch, key, label) -> None:
    import socket

    def unknown(*_args, **_kwargs):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", unknown)
    body = client.put("/api/settings", json={key: "http://no.such.host.invalid/"}).json()
    assert body["error"] == "ssrf_blocked"
    assert body["message"].startswith(label + " ")
    assert "can’t be found" in body["message"]
    assert key not in body["message"]


def test_a_refused_base_url_is_named_as_the_page_names_it(client) -> None:
    body = client.put("/api/settings", json={"base_url": "http://me:secret@192.168.1.5/"}).json()
    assert body["error"] == "invalid_url"
    assert body["message"].startswith("Web address ")
    assert "base_url" not in body["message"]


def test_an_address_with_a_password_in_it_is_refused_for_that(client) -> None:
    resp = client.put("/api/settings", json={"base_url": "http://me:secret@192.168.1.5/"})
    assert resp.status_code == 400
    message = resp.json()["message"]
    assert "password" in message and "secret" not in message


def test_there_is_no_card_for_an_app_mediaman_does_not_use_nor_for_nzbget(client) -> None:
    context = client.get("/settings?pane=1").json()
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    html = "".join(
        env.get_template(f"settings/_sec_{name}.html").render(**context)
        for name in ("connections", "email", "ai")
    )
    for gone in ("intg-sonarr", "intg-radarr", "intg-nzbget", "plex_public_url"):
        assert f'id="{gone}"' not in html
    assert 'id="intg-plex"' in html


def test_what_the_page_no_longer_shows_is_neither_answered_nor_lost(client, conn) -> None:
    insert_settings(conn, sonarr_url="http://sonarr.example.com", nzbget_username="reader")
    for key in ("radarr_api_key", "nzbget_password"):
        insert_settings(conn, **{key: "cipher"}, encrypted=1)

    assert client.put("/api/settings", json={"keep_free_gb": 9}).status_code == 200

    stored = client.get("/api/settings").json()
    gone = {"sonarr_url", "nzbget_username", "radarr_api_key", "nzbget_password"}
    assert not gone & stored.keys()
    kept = {row[0] for row in conn.execute("SELECT key FROM settings")}
    assert gone <= kept


def test_the_newsletter_send_panel_offers_cancel_before_send() -> None:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    html = env.get_template("settings/_sec_email.html").render(settings={}, timezones=[])
    assert html.index('id="btn-cancel-newsletter"') < html.index('id="btn-confirm-newsletter"')


def test_the_weekly_email_has_left_users_for_email() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True)
    users = env.get_template("settings/_sec_users.html").render(settings={})
    assert "Send now" not in users and "Guest subscribers" not in users
    assert "setg-newsletter" not in users
    pane = (Path(_TEMPLATE_DIR) / "panes" / "_settings.html").read_text()
    assert '("newsletter"' not in pane


def _cleanup(**settings: object) -> str:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    return env.get_template("settings/_sec_cleanup.html").render(settings=settings)


def _tag(html: str, element: str, **attrs: str) -> str:
    for tag in re.findall(rf"<{element}\b[^>]*>", html):
        if all(f'{name}="{value}"' in tag for name, value in attrs.items()):
            return tag
    raise AssertionError(f"no <{element}> with {attrs}")


def test_cleanup_offers_the_stored_choices_and_the_defaults_for_the_rest() -> None:
    html = _cleanup(eviction_mode="off", keep_free_gb=30)
    assert 'value="off"' in _tag(html, "input", id="eviction_mode")
    assert 'aria-checked="false"' in _tag(html, "span", **{"data-target": "eviction_mode"})
    assert 'value="30"' in _tag(html, "input", id="keep_free_gb")
    assert 'value="250"' in _tag(html, "input", id="daily_limit_gb")
    assert 'value="true"' in _tag(html, "input", id="daily_limit_on")


def test_with_no_eviction_mode_stored_the_page_shows_it_off() -> None:
    for saved in (None, "", "soon"):
        html = _cleanup(eviction_mode=saved)
        assert 'value="off"' in _tag(html, "input", id="eviction_mode")
        assert 'aria-checked="false"' in _tag(html, "span", **{"data-target": "eviction_mode"})
        assert 'href="#setg-cleanup"' in _extras(settings={"eviction_mode": saved})
    # a mode that is on stays as saved, quoted or not
    assert 'value="on"' in _tag(_cleanup(eviction_mode='"ON"'), "input", id="eviction_mode")


def test_a_mode_saved_as_a_trial_run_is_shown_as_off() -> None:
    html = _cleanup(eviction_mode="trial")
    assert 'value="off"' in _tag(html, "input", id="eviction_mode")
    assert 'aria-checked="false"' in _tag(html, "span", **{"data-target": "eviction_mode"})
    assert "trial run" not in html.lower()


_CLEANUP_ROWS = ["keep_free_gb", "evict_only_recoverable", "daily_limit_on", "daily_limit_gb"]


@pytest.mark.parametrize(
    ("saved", "hidden"),
    [
        ({"eviction_mode": "on"}, []),
        ({"eviction_mode": "off"}, _CLEANUP_ROWS),
        ({"eviction_mode": "on", "daily_limit_on": False}, ["daily_limit_gb"]),
    ],
)
def test_cleanup_is_served_with_only_the_rows_its_switches_call_for(saved, hidden) -> None:
    html = _cleanup(**saved)
    assert re.findall(r'data-row="(\w+)"', html) == _CLEANUP_ROWS
    assert re.findall(r'data-row="(\w+)" hidden', html) == hidden


@pytest.mark.parametrize("on", [True, False])
def test_cleanup_is_served_with_the_words_of_each_switchs_position(on: bool) -> None:
    html = _cleanup(
        eviction_mode="on" if on else "off", daily_limit_on=on, evict_only_recoverable=on
    )
    for switch in ("eviction_mode", "daily_limit_on", "evict_only_recoverable"):
        assert (f'data-while="{switch}" data-away' in html) is not on
        assert (f'data-unless="{switch}" data-away' in html) is on


def test_cleanups_rows_say_the_decided_words() -> None:
    html = _cleanup()
    for words in (
        "Deletes the longest untouched titles when a disk runs short.",
        "Nothing is deleted. Downloads wait when their disk is full.",
        "A download that needs more waits.<",
    ):
        assert words in html
    assert 'data-say-range="Enter 1 to 1,000 GB."' in _tag(html, "input", id="keep_free_gb")
    assert 'data-say-range="Enter 10 to 10,000 GB."' in _tag(html, "input", id="daily_limit_gb")


def _permission(state: str, line: str | None) -> str:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    html = env.get_template("settings/_sec_cleanup.html").render(
        settings={"disk_thresholds": {"1": {"path": "/media/films"}, "2": {"path": "/media/tv"}}},
        plex_libraries_selected=["1", "2"],
        setup_state={"delete": {"state": state, "line": line}},
    )
    return html[html.index("Permission to delete") :]


def test_cleanup_says_what_may_be_deleted_in_and_offers_no_line_where_none_is_needed() -> None:
    card = _permission("ok", None)
    assert "mediaman may delete in /media/films and /media/tv." in card
    assert "Show how" not in card and "data-copy" not in card


def test_cleanup_offers_the_line_to_add_folded_away_with_copy() -> None:
    line = "MEDIAMAN_DELETE_ROOTS: /media/films:/media/tv"
    card = _permission("none", line)
    assert "Show how" in card
    assert f'data-copy="{line}"' in card
    assert 'id="perm-how" hidden' in card


@pytest.mark.parametrize(
    ("given", "says"),
    [
        ({"setup_waiting": True}, 'data-waiting="yes"'),
        ({"plex_trouble": "Plex is another server."}, "Plex is another server."),
    ],
)
def test_overview_says_why_nothing_happens(given, says) -> None:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    page = env.get_template("settings/_sec_overview.html")

    assert says in page.render(settings={}, **given)
    assert says not in page.render(settings={})


def test_the_page_is_told_that_searching_waits_for_setup(client, templates_stub) -> None:
    client.get("/settings?pane=1", headers={"sec-fetch-mode": "cors"})

    given = templates_stub.TemplateResponse.call_args.args[2]
    assert given["setup_waiting"] is True and given["plex_trouble"] is None


def _extras(**context: object) -> str:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    html = env.get_template("settings/_sec_overview.html").render(**context)
    return (
        html[html.index('class="ov-extras"') :].split("</section>")[0]
        if 'class="ov-extras"' in html
        else ""
    )


@pytest.mark.parametrize(("waiting", "ahead"), [(True, True), (False, False)])
def test_what_is_left_to_set_up_stands_above_the_disks_only_until_setup_is_finished(
    waiting: bool, ahead: bool
) -> None:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    html = env.get_template("settings/_sec_overview.html").render(
        settings={}, setup_waiting=waiting
    )

    for part in ("data-ov-setup", 'class="ov-extras"'):
        assert html.count(part) == 1
        assert (html.index(part) < html.index('id="ov-disks"')) is ahead
        assert (html.index(part) < html.index('id="ov-status"')) is ahead
    assert 'role="group" aria-label="Status"' in html


def test_the_overview_offers_cleanup_only_while_eviction_is_off() -> None:
    assert 'href="#setg-cleanup"' not in _extras(settings={"eviction_mode": "on"})
    assert 'href="#setg-cleanup"' in _extras(settings={"eviction_mode": "off"})


def test_the_page_is_given_whether_the_engine_is_on(client, monkeypatch) -> None:
    assert client.get("/settings?pane=1").json()["engine_on"] is False
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    assert client.get("/settings?pane=1").json()["engine_on"] is True


@pytest.mark.parametrize("section", ["_sec_connections.html", "_sec_overview.html"])
def test_settings_offers_no_docker_connection(section) -> None:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    html = env.get_template(f"settings/{section}").render(settings={})
    assert "docker" not in html.lower()


@pytest.mark.parametrize(
    ("key", "label"),
    [("keep_free_gb", "Keep free on each disk"), ("daily_limit_gb", "Most per disk each day")],
)
def test_a_cleanup_number_is_named_as_its_row_is(key: str, label: str) -> None:
    assert f'aria-label="{label}, in GB"' in _tag(_cleanup(), "input", id=key)
