"""The server side of the settings page: what it offers, checks and refuses."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.responses import JSONResponse
from jinja2 import Environment, FileSystemLoader

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.auth.reauth import grant_recent_reauth, revoke_reauth
from mediaman.platform.rate_limit import limiters
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.settings import router
from mediaman.web.routes.settings.testers import TEST_CACHE, TESTERS
from tests.helpers.factories import insert_settings
from tests.helpers.templates import with_app_globals


@pytest.fixture(autouse=True)
def _no_cached_tests():
    TEST_CACHE.clear()
    yield
    TEST_CACHE.clear()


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
    """The choices of the general section, drawn from what the page is given."""
    context = client.get("/settings?pane=1").json()
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    parser = _Selects()
    parser.feed(env.get_template("settings/_sec_general.html").render(**context))
    return parser.selects


def _chosen(options: list[tuple[str, str, bool]]) -> list[tuple[str, str]]:
    return [(value, label) for value, label, chosen in options if chosen]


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


def test_automatic_checks_are_limited_too(client) -> None:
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
    body = {"json": {"sonarr_url": "http://169.254.169.254/"}}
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


def test_a_test_that_outlives_a_save_is_not_kept_for_the_new_settings(client, monkeypatch) -> None:
    def saved_meanwhile(_settings):
        body = {"openai_api_key": "a-new-key"}
        assert client.put("/api/settings", json=body).status_code == 200
        return JSONResponse({"ok": True})

    monkeypatch.setitem(TESTERS, "openai", saved_meanwhile)
    assert client.post("/api/settings/test/openai").json()["ok"] is True
    monkeypatch.setitem(
        TESTERS, "openai", lambda _settings: JSONResponse({"ok": False, "error": "x"})
    )
    assert client.post("/api/settings/test/openai").json()["ok"] is False


def test_a_test_that_a_save_did_not_touch_is_kept(client, monkeypatch) -> None:
    runs = []

    def tester(_settings):
        runs.append(1)
        assert client.put("/api/settings", json={"scan_time": "10:00"}).status_code == 200
        return JSONResponse({"ok": True})

    monkeypatch.setitem(TESTERS, "openai", tester)
    for _ in range(2):
        assert client.post("/api/settings/test/openai").json()["ok"] is True
    assert len(runs) == 1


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
        ("sonarr_public_url", "Sonarr Public URL"),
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
    assert body["message"].startswith("Base URL ")
    assert "base_url" not in body["message"]


def test_a_blocked_address_is_still_refused_by_the_page_name(client) -> None:
    resp = client.put("/api/settings", json={"radarr_url": "http://169.254.169.254/"})
    assert resp.status_code == 400
    assert resp.json()["message"].startswith("Radarr URL ")


def test_an_address_with_a_password_in_it_is_refused_for_that(client) -> None:
    resp = client.put("/api/settings", json={"base_url": "http://me:secret@192.168.1.5/"})
    assert resp.status_code == 400
    message = resp.json()["message"]
    assert "password" in message and "secret" not in message


def test_the_page_has_no_plex_or_nzbget_public_url_but_keeps_the_arr_ones(client) -> None:
    context = client.get("/settings?pane=1").json()
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    html = env.get_template("settings/_sec_integrations.html").render(**context)
    for gone in ("plex_public_url", "nzbget_public_url"):
        assert f'id="{gone}"' not in html
    for kept in ("sonarr_public_url", "radarr_public_url"):
        assert f'id="{kept}"' in html


def test_a_save_without_the_removed_fields_keeps_what_is_stored(client, conn) -> None:
    from tests.helpers.factories import insert_settings

    insert_settings(
        conn, plex_public_url="http://plex.example.com", nzbget_public_url="http://n.example.com"
    )
    assert client.put("/api/settings", json={"grace_days": 9}).status_code == 200
    stored = client.get("/api/settings").json()
    assert stored["plex_public_url"] == "http://plex.example.com"
    assert stored["nzbget_public_url"] == "http://n.example.com"


def test_the_newsletter_send_panel_offers_cancel_before_send() -> None:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    html = env.get_template("settings/_sec_newsletter.html").render()
    assert html.index('id="btn-cancel-newsletter"') < html.index('id="btn-confirm-newsletter"')


def test_the_weekly_email_is_a_card_of_users_and_has_no_section_of_its_own() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True)
    users = env.get_template("settings/_sec_users.html").render(settings={})
    assert "Send now" in users and "Guest subscribers" not in users
    assert users.index('id="user-list"') < users.index('id="setg-newsletter"')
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
    assert "disabled" not in _tag(html, "input", id="daily_limit_gb")
    assert 'value="true"' in _tag(html, "input", id="daily_limit_on")


_ARR = {"radarr_url": "http://r", "radarr_api_key": "k"}


def test_a_mode_nothing_knows_is_shown_as_the_eviction_run_reads_it() -> None:
    for saved in ("soon", "", None):
        with_arr = _cleanup(eviction_mode=saved, **_ARR)
        assert 'value="on"' in _tag(with_arr, "input", id="eviction_mode")
        assert 'aria-checked="true"' in _tag(with_arr, "span", **{"data-target": "eviction_mode"})
        without = _cleanup(eviction_mode=saved)
        assert 'value="off"' in _tag(without, "input", id="eviction_mode")
        assert 'aria-checked="false"' in _tag(without, "span", **{"data-target": "eviction_mode"})
    # a mode that is known stays as saved, quoted or not
    assert 'value="on"' in _tag(_cleanup(eviction_mode='"ON"'), "input", id="eviction_mode")


def test_a_mode_saved_as_a_trial_run_is_shown_as_off() -> None:
    html = _cleanup(eviction_mode="trial")
    assert 'value="off"' in _tag(html, "input", id="eviction_mode")
    assert 'aria-checked="false"' in _tag(html, "span", **{"data-target": "eviction_mode"})
    assert "trial run" not in html.lower()


def test_cleanup_shuts_the_daily_limit_field_while_its_switch_is_off() -> None:
    html = _cleanup(daily_limit_on=False, daily_limit_gb=400)
    assert "disabled" in _tag(html, "input", id="daily_limit_gb")
    assert 'value="false"' in _tag(html, "input", id="daily_limit_on")
    assert "tog on" not in _tag(html, "span", **{"data-target": "daily_limit_on"})


def test_the_check_is_off_and_shut_with_no_radarr_or_sonarr_whatever_is_stored() -> None:
    html = _cleanup(evict_only_recoverable=True)
    switch = _tag(html, "span", **{"data-target": "evict_only_recoverable"})
    assert 'aria-disabled="true"' in switch and "tog on" not in switch
    assert 'value="false"' in _tag(html, "input", id="evict_only_recoverable")
    assert "there is no Radarr or Sonarr set up" in html


def test_with_the_engine_on_the_check_needs_no_radarr_or_sonarr() -> None:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    html = env.get_template("settings/_sec_cleanup.html").render(settings={}, engine_on=True)
    switch = _tag(html, "span", **{"data-target": "evict_only_recoverable"})
    assert "tog on" in switch and 'aria-disabled="true"' not in switch
    assert 'data-engine-on="true"' in switch
    assert 'value="true"' in _tag(html, "input", id="evict_only_recoverable")
    assert 'value="on"' in _tag(html, "input", id="eviction_mode")
    assert "Radarr" not in re.search(r'data-sub-arr="([^"]*)"', switch).group(1)


def test_the_check_is_on_by_default_once_an_arr_is_set_up() -> None:
    html = _cleanup(sonarr_url="http://sonarr:8989", sonarr_api_key="****")
    switch = _tag(html, "span", **{"data-target": "evict_only_recoverable"})
    assert "tog on" in switch and "aria-disabled" not in switch
    assert 'value="true"' in _tag(html, "input", id="evict_only_recoverable")
    # a URL with no key is no way to ask
    assert "tog on" not in _tag(
        _cleanup(sonarr_url="http://sonarr:8989"),
        "span",
        **{"data-target": "evict_only_recoverable"},
    )


def test_the_downloads_folder_is_set_under_libraries_and_paths_and_not_under_cleanup() -> None:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    libraries = env.get_template("settings/_sec_libraries.html").render(
        settings={"import_fix_folder": "/downloads/done"}
    )
    assert 'value="/downloads/done"' in _tag(libraries, "input", id="import_fix_folder")
    assert "import_fix_folder" not in _cleanup()


def _extras(**context: object) -> str:
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    html = env.get_template("settings/_sec_overview.html").render(**context)
    return html[html.index('id="ov-extras-h"') :] if 'id="ov-extras-h"' in html else ""


def test_the_overview_offers_cleanup_only_when_eviction_is_off_by_default() -> None:
    assert 'href="#setg-cleanup"' in _extras(settings={})
    # with the engine on, eviction starts on without Radarr or Sonarr, as the cleanup section shows it
    assert 'href="#setg-cleanup"' not in _extras(settings={}, engine_on=True)
    assert 'href="#setg-cleanup"' not in _extras(settings={**_ARR})


def test_the_page_is_given_whether_the_engine_is_on(client, monkeypatch) -> None:
    assert client.get("/settings?pane=1").json()["engine_on"] is False
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    assert client.get("/settings?pane=1").json()["engine_on"] is True
