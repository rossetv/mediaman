"""First-time setup in Chromium and WebKit, against the stand-in app (tests/e2e/watch): an
install with no account is set up from the code in its log to the app, the refusal screens
show, an unfinished setup resumes where it stopped, and Sign in with Plex finds a server or says
why it could not. The library step brings titles in from a Sonarr and a Radarr, from Plex, or
from nowhere. plex.tv, Radarr, Sonarr and NZBGet are the stand-in's fakes."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from mediaman.web.cookies import PLAIN_SESSION_COOKIE
from tests.e2e.watch import library, states
from tests.e2e.watch.app import WatchApp, running

pytestmark = pytest.mark.e2e

CODE = f"{states.SETUP_CODE[:4]}-{states.SETUP_CODE[4:]}"
PASSWORD = "Quiet-Engines-at-dawn-2026"
PLEX_TOKEN = "plex-tv-e2e"
STEP = "form.su-step:not([hidden])"


def _open(browser, tmp_path, state: str) -> Iterator[tuple[WatchApp, object]]:
    with running(tmp_path, state) as app:
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        # Plex's own page opens in a new tab; this machine does not reach it.
        context.route(re.compile(r"^(?!http://127\.0\.0\.1)"), lambda route: route.abort())
        page = context.new_page()
        yield app, page
        context.close()
        assert app.escaped() == []


@pytest.fixture
def fresh(browser, tmp_path) -> Iterator[tuple[WatchApp, object]]:
    yield from _open(browser, tmp_path, "fresh")


def _step(page) -> str:
    return page.locator(STEP).get_attribute("data-step")


def _at(page, step: str) -> None:
    page.wait_for_selector(f'{STEP}[data-step="{step}"]')


def _create_account(page, app: WatchApp) -> None:
    page.goto(f"{app.url}/setup")
    page.fill("#su-code", CODE)
    page.click(f'{STEP} button[type="submit"]')
    _at(page, "account")
    page.fill("#su-user", "amy")
    page.fill("#su-pass", PASSWORD)
    page.click(f'{STEP} button[type="submit"]')
    _at(page, "plex")


def _through_libraries(page, app: WatchApp) -> None:
    """From the code to the library step: Plex typed in and its Films library picked."""
    _create_account(page, app)
    page.click("#plex-manual-toggle")
    page.fill("#plex_url", "http://plex.test:32400")
    page.fill("#plex_token", "plex-e2e")
    page.click('[data-svc="plex"] .su-check-btn')
    page.wait_for_selector('[data-svc="plex"] .su-res:not(:empty)')
    page.click(f'{STEP} button[type="submit"]')
    _at(page, "libraries")
    page.wait_for_selector("#lib-pills button")
    # Only Films: a pill that is on is turned off, and the one that is off is turned on.
    for lib, want in (("1", "true"), ("2", "false"), ("3", "false")):
        pill = page.locator(f'#lib-pills button[data-lib="{lib}"]')
        if pill.get_attribute("aria-pressed") != want:
            pill.click()
    page.click(f'{STEP} button[type="submit"]:not([disabled])')
    _at(page, "source")


def _start_empty(page, app: WatchApp) -> None:
    """Start empty: each library given a folder of its own that is there, and nothing brought in."""
    page.click('.su-src-card[data-src="empty"]')
    page.wait_for_selector("#src-plex-list input")
    for n, box in enumerate(page.locator("#src-plex-list input").all()):
        folder = app.data / f"e2e-roots/empty-{n}"
        folder.mkdir(parents=True, exist_ok=True)
        box.fill(str(folder))
    page.click("#src-plex-run:not([disabled])")


def _roots(app: WatchApp) -> dict[str, Path]:
    """The folders the stand-in Sonarr and Radarr say their titles are in, under the app's data."""
    return {name: app.data / path for name, path in states.IMPORT_ROOTS.items()}


def _fill_arrs(page) -> None:
    page.click('.su-src-card[data-src="arr"]')
    page.fill("#src-sonarr-url", states.IMPORT_SONARR)
    page.fill("#src-sonarr-key", "sonarr-lib-key")
    page.fill("#src-radarr-url", states.IMPORT_RADARR)
    page.fill("#src-radarr-key", "radarr-lib-key")


def _stats(page) -> dict[str, str]:
    """The summary's figures by label."""
    page.wait_for_selector("#src-result .su-stats")
    return {
        row.locator("dt").inner_text(): row.locator("dd").inner_text()
        for row in page.locator("#src-result .su-stats > div").all()
    }


def test_a_fresh_install_is_set_up_from_the_code_to_the_app(fresh) -> None:
    app, page = fresh
    # Nobody can sign in yet: the sign-in page sends the visitor to setup.
    page.goto(f"{app.url}/login")
    assert urlsplit(page.url).path == "/setup"

    _create_account(page, app)

    page.click("#plex-manual-toggle")
    page.fill("#plex_url", "http://plex.test:32400")
    page.fill("#plex_token", "plex-e2e")
    page.click('[data-svc="plex"] .su-check-btn')
    page.wait_for_selector('[data-svc="plex"] .su-res:not(:empty)')
    page.click(f'{STEP} button[type="submit"]')
    _at(page, "libraries")
    page.wait_for_selector("#lib-pills button")
    page.click("#lib-pills button")
    page.click(f'{STEP} button[type="submit"]:not([disabled])')
    _at(page, "source")
    _start_empty(page, app)
    _at(page, "apps")

    page.fill("#client_url", "http://nzbget.test:6789")
    page.fill("#client_username", "nzbget")
    page.fill("#client_password", "nzbget-e2e")
    page.click('[data-svc="nzbget"] .su-check-btn')
    page.wait_for_selector('[data-svc="nzbget"] .su-res:not(:empty)')
    page.click(f'{STEP} button[type="submit"]')
    _at(page, "email")
    page.click(f"{STEP} [data-skip]")
    _at(page, "address")
    page.click(f"{STEP} [data-skip]")
    _at(page, "done")

    # What was typed is saved: NZBGet as the download client, its password never answered.
    saved = page.request.get(f"{app.url}/api/settings").json()
    assert saved["plex_url"] == "http://plex.test:32400"
    clients = page.request.get(f"{app.url}/api/engine/clients").json()["clients"]
    assert [(c["url"], c["category_tv"], c["has_password"]) for c in clients] == [
        ("http://nzbget.test:6789", "mm-tv", True)
    ]
    with page.expect_navigation(url=f"{app.url}/"):
        page.click(f'{STEP} button[type="submit"]')
    assert urlsplit(page.url).path == "/"
    assert page.request.get(f"{app.url}/api/setup/state").json()["progress"]["finished"] is True


def test_a_too_short_username_is_tied_to_its_line_only_while_the_line_shows(fresh) -> None:
    app, page = fresh
    page.goto(f"{app.url}/setup")
    page.fill("#su-code", CODE)
    page.click(f'{STEP} button[type="submit"]')
    _at(page, "account")
    page.fill("#su-user", "ab")
    page.click(f'{STEP} button[type="submit"]')
    user = page.locator("#su-user")
    assert user.get_attribute("aria-invalid") == "true"
    assert user.get_attribute("aria-describedby") == "acct-msg"
    assert page.locator("#acct-msg").get_attribute("role") == "alert"
    page.fill("#su-user", "abc")
    assert user.get_attribute("aria-invalid") is None
    assert user.get_attribute("aria-describedby") is None


def test_a_wrong_code_keeps_the_welcome_step_and_the_right_one_goes_on(fresh) -> None:
    app, page = fresh
    page.goto(f"{app.url}/setup")
    page.fill("#su-code", "AAAA-AAAA")
    page.click(f'{STEP} button[type="submit"]')
    page.wait_for_selector("#su-code-hint.is-bad")
    assert _step(page) == "welcome"
    page.fill("#su-code", CODE.lower())
    page.click(f'{STEP} button[type="submit"]')
    _at(page, "account")


@pytest.mark.parametrize(
    ("state", "title"),
    [("fresh_closed", "Setup has closed"), ("fresh_spent", "That code no longer works")],
)
def test_a_closed_or_spent_setup_says_so_and_takes_no_code(browser, tmp_path, state, title) -> None:
    with running(tmp_path, state) as app:
        context = browser.new_context()
        page = context.new_page()
        page.goto(f"{app.url}/setup")
        _at(page, "stop")
        assert page.locator("#su-stop-title").inner_text() == title
        assert page.locator("#su-code").is_hidden()
        assert page.locator("#su-copy").is_visible()
        # The right code is refused too, so nothing past the screen can be reached.
        answer = page.request.post(
            f"{app.url}/api/setup/code",
            data={"code": states.SETUP_CODE},
            headers={"Origin": app.url},
        )
        assert answer.status in (403, 409)
        context.close()


def test_reached_through_a_proxy_the_home_address_is_a_pattern_with_nothing_to_copy(fresh) -> None:
    app, page = fresh

    def away(route) -> None:
        state = route.fetch().json()
        route.fulfill(json={**state, "refused": "away"})

    page.route("**/api/setup/state", away)
    page.goto(f"{app.url}/setup")
    _at(page, "stop")
    pattern = page.locator("#su-stop-code-text").inner_text()
    assert pattern.startswith("http://<") and pattern.endswith(">")
    assert page.locator("#su-copy").is_hidden()


def test_sign_in_with_plex_finds_the_server_and_saves_it_without_the_token(fresh) -> None:
    app, page = fresh
    _create_account(page, app)
    page.click("#plex-signin")
    page.wait_for_selector("#plex-found:not([hidden])", timeout=20000)
    assert "Plex" in page.locator("#plex-found-name").inner_text()
    assert page.locator(f"{STEP} button[type=submit]").is_enabled()
    saved = page.request.get(f"{app.url}/api/settings").json()
    assert saved["plex_url"] == "http://plex.test:32400"
    # The token plex.tv gave stays on the server.
    assert PLEX_TOKEN not in page.content()
    assert PLEX_TOKEN not in page.request.get(f"{app.url}/api/settings").text()


def test_sign_in_with_plex_keeps_focus_on_the_step_it_is_at(fresh) -> None:
    app, page = fresh
    _create_account(page, app)
    page.click("#plex-signin")
    page.wait_for_function("document.activeElement && document.activeElement.id === 'plex-wait'")
    page.wait_for_selector("#plex-found:not([hidden])", timeout=20000)
    assert page.evaluate("document.activeElement.matches('form.su-step .su-next')")
    assert page.evaluate("document.activeElement.closest('form').dataset.step") == "plex"


def test_sign_in_with_plex_says_so_when_the_account_has_no_server(fresh) -> None:
    app, page = fresh
    app.plex_tv("no_server")
    _create_account(page, app)
    page.click("#plex-signin")
    page.wait_for_selector("#plex-fail:not([hidden])", timeout=20000)
    assert "no server of its own" in page.locator("#plex-fail").inner_text()
    assert page.locator("#plex-found").is_hidden()
    assert page.locator(f"{STEP} button[type=submit]").is_disabled()
    assert not page.request.get(f"{app.url}/api/settings").json().get("plex_url")


def test_an_unfinished_setup_resumes_at_the_library_step_when_it_was_never_answered(
    browser, tmp_path
):
    with running(tmp_path, "setup_partial") as app:
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_cookies(
            [
                {
                    "name": PLAIN_SESSION_COOKIE,
                    "value": app.token("amy"),
                    "url": app.url,
                    "httpOnly": True,
                    "sameSite": "Lax",
                }
            ]
        )
        page = context.new_page()
        page.goto(f"{app.url}/setup")
        # The library question was never answered, so it comes first, once.
        _at(page, "source")
        progress = app.get_json("/api/setup/state", who="amy")["progress"]
        done = [p["name"] for p in progress["steps"] if p["state"] == "done"]
        assert done == ["account", "plex", "libraries"]
        assert progress["next"] == "address"
        page.goto(f"{app.url}/settings/overview")
        # The six steps, and a row for the indexer this half-made install has not got.
        page.wait_for_selector('[data-setup-count]:has-text("3 of 7 done")')
        page.wait_for_selector('.setup-card-name:text-is("Indexer")')
        # The open steps' badge sits beside Overview's line without cutting it short.
        line = page.locator('.stx-link[data-sec="overview"] .stx-link__sub')
        page.wait_for_selector('.stx-link[data-sec="overview"] .stx-badge')
        assert line.evaluate("e => e.scrollWidth <= e.clientWidth")
        context.close()


def test_starting_empty_moves_on_and_is_remembered(fresh) -> None:
    app, page = fresh
    _through_libraries(page, app)
    assert page.locator(f"{STEP} button.su-next").is_disabled()
    _start_empty(page, app)
    _at(page, "apps")
    page.reload()
    # Answered once: the page does not ask again, and nothing was brought in.
    _at(page, "apps")
    job = page.request.get(f"{app.url}/api/setup/import").json()["job"]
    assert job is None or job["kind"] == "scan"


def test_each_librarys_folder_example_follows_what_it_holds(fresh) -> None:
    app, page = fresh
    _through_libraries(page, app)
    page.click('.su-src-card[data-src="empty"]')
    folder = page.locator("#src-plex-list input").first
    assert folder.get_attribute("placeholder") == "/media/films"
    page.select_option("#src-plex-list select", "tv")
    assert folder.get_attribute("placeholder") == "/media/tv"


def test_an_import_from_sonarr_and_radarr_shows_what_would_come_across_then_brings_it(
    fresh,
) -> None:
    app, page = fresh
    _through_libraries(page, app)
    _fill_arrs(page)
    page.click("#src-check")
    page.wait_for_selector("#src-apply")
    assert _stats(page) == {
        "Shows": "1",
        "Films": "2",
        "Episodes with files": "1",
        "Still wanted": "2",
    }
    # Their folders are not mounted here: the summary names each once, and Import waits.
    for folder in _roots(app).values():
        assert page.locator("#src-result").inner_text().count(str(folder)) == 1
    assert page.locator("#src-apply").is_disabled()
    assert "marked above" in page.locator("#src-result .login-msg").inner_text()

    for folder in _roots(app).values():
        folder.mkdir(parents=True)
    page.click("#src-redo")
    page.wait_for_selector("#src-apply:not([disabled])")
    assert page.locator("#src-result .login-msg").count() == 0
    page.click("#src-apply")
    page.wait_for_selector("#src-result .su-ok")
    assert page.locator(f"{STEP} button.su-next").is_enabled()
    # The keys were used for the import and are neither kept nor shown again.
    assert page.input_value("#src-sonarr-key") == ""
    saved = page.request.get(f"{app.url}/api/settings").text()
    assert "sonarr-lib-key" not in saved and "radarr-lib-key" not in saved
    page.click(f"{STEP} button.su-next")
    _at(page, "apps")


def test_an_address_the_app_refuses_is_marked_on_its_field(fresh) -> None:
    app, page = fresh
    _through_libraries(page, app)
    page.click('.su-src-card[data-src="arr"]')
    page.fill("#src-sonarr-url", "http://169.254.169.254:8989")
    page.fill("#src-sonarr-key", "sonarr-lib-key")
    page.click("#src-check")
    page.wait_for_selector('#src-sonarr-url[aria-invalid="true"]')
    assert page.locator("#src-job").is_hidden()
    assert page.locator("#src-radarr-url").get_attribute("aria-invalid") is None


def _plex_choice(page) -> None:
    page.click('.su-src-card[data-src="plex"]')
    # Plex is read first when nothing of it is scanned; then its libraries are listed.
    page.wait_for_selector("#src-plex-list .su-plib", timeout=60000)
    assert page.locator("#src-plex-list .su-plib").count() == 1
    assert page.locator("#src-plex-list .su-plib b").inner_text() == "Films"


def test_adopting_from_plex_lists_the_library_then_brings_its_titles(fresh) -> None:
    app, page = fresh
    _through_libraries(page, app)
    _plex_choice(page)
    # Plex's own folder is not here, so Adopt waits for one that is.
    folder = app.data / states.PLEX_FILMS
    for film in library.MOVIES:
        named = folder / f"{film.title} ({film.year})" / f"{film.title}.mkv"
        named.parent.mkdir(parents=True, exist_ok=True)
        named.write_bytes(b"")
    page.fill("#plib-f-0", str(folder))
    # The token typed beside the libraries is saved as a setting before the adoption starts.
    assert page.locator("#src-plex #src-tmdb-token").is_visible()
    page.fill("#src-tmdb-token", "tmdb-read-e2e")
    page.wait_for_selector("#src-plex-run:not([disabled])")
    page.click("#src-plex-run")
    page.wait_for_selector("#src-result .su-ok", timeout=60000)
    assert _stats(page)["Films"] == str(len(library.MOVIES))
    assert page.request.get(f"{app.url}/api/settings").json()["tmdb_read_token"] == "****"
    assert page.locator(f"{STEP} button.su-next").is_enabled()
    page.click(f"{STEP} button.su-next")
    _at(page, "apps")


def test_adopting_from_a_folder_holding_none_of_the_titles_says_nothing_came_across(fresh) -> None:
    app, page = fresh
    _through_libraries(page, app)
    _plex_choice(page)
    empty = app.data / states.PLEX_FILMS  # Plex's folder, with none of its files in it
    empty.mkdir(parents=True)
    page.fill("#plib-f-0", str(empty))
    page.wait_for_selector("#src-plex-run:not([disabled])")
    page.click("#src-plex-run")
    page.wait_for_selector("#src-result .login-msg.is-wait", timeout=60000)

    # Not a success: no green tick, the skipped list is open, and Continue is still there.
    assert page.locator("#src-result .su-ok").count() == 0
    assert page.locator("#src-result .su-res-h").inner_text() == "Nothing came across"
    assert page.locator("#src-result details.su-skipped").get_attribute("open") is not None
    assert str(len(library.MOVIES)) + " titles" in page.locator("#src-result summary").inner_text()
    assert page.locator(f"{STEP} button.su-next").is_enabled()

    # Back returns to the folder to put right, and a folder that holds the films then works.
    page.click("#src-back")
    assert page.locator("#src-result").is_hidden()
    assert page.input_value("#plib-f-0") == str(empty)
    for film in library.MOVIES:
        named = empty / f"{film.title} ({film.year})" / f"{film.title}.mkv"
        named.parent.mkdir(parents=True, exist_ok=True)
        named.write_bytes(b"")
    page.click("#src-plex-run")
    page.wait_for_selector("#src-result .su-ok", timeout=60000)
    assert _stats(page)["Films"] == str(len(library.MOVIES))


def test_titles_that_came_across_without_some_files_are_a_note_apart_from_those_that_could_not(
    fresh,
) -> None:
    app, page = fresh
    _through_libraries(page, app)
    _plex_choice(page)
    folder = app.data / states.PLEX_FILMS
    for film in library.MOVIES:
        named = folder / f"{film.title} ({film.year})" / f"{film.title}.mkv"
        named.parent.mkdir(parents=True, exist_ok=True)
        named.write_bytes(b"")
    page.fill("#plib-f-0", str(folder))

    def with_partial(route) -> None:
        body = route.fetch().json()
        if body.get("state") == "done":
            body["summary"]["partial"] = [
                {"title": "Brass Sparrow", "reason": "1 file was left out (file is loose)"},
                {"title": "Lowlands", "reason": "2 files were left out (file is loose)"},
            ]
            body["summary"]["partial_total"] = 2
        route.fulfill(json=body)

    page.route(re.compile(r"/api/setup/import/[\w-]{10,}$"), with_partial)
    page.wait_for_selector("#src-plex-run:not([disabled])")
    page.click("#src-plex-run")
    page.wait_for_selector("#src-result .su-ok", timeout=60000)

    summary = page.locator("#src-result details.su-skipped summary")
    assert summary.count() == 1
    assert summary.inner_text() == "2 titles came across with some files left out"
    page.click("#src-result details.su-skipped summary")
    assert "Brass Sparrow" in page.locator("#src-result details.su-skipped").inner_text()
    assert "can’t come across" not in page.locator("#src-result").inner_text()


def test_a_folder_that_is_refused_shows_the_servers_words(fresh) -> None:
    app, page = fresh
    _through_libraries(page, app)
    _plex_choice(page)
    missing = app.data / "e2e-roots" / "not-mounted"
    page.fill("#plib-f-0", str(missing))
    page.click("#src-plex-run")
    page.wait_for_selector("#src-fail:not([hidden])")
    assert str(missing) in page.locator("#src-fail-t").inner_text()
    assert page.locator(f"{STEP} button.su-next").is_disabled()


def test_continue_stays_on_after_starting_empty_and_coming_back(fresh) -> None:
    app, page = fresh
    _through_libraries(page, app)
    _start_empty(page, app)
    _at(page, "apps")
    page.click(f"{STEP} [data-back]")
    _at(page, "source")
    assert page.locator(f"{STEP} button.su-next").is_enabled()
    page.goto(f"{app.url}/setup/source")
    _at(page, "source")
    assert page.locator(f"{STEP} button.su-next").is_enabled()


def test_once_setup_is_finished_the_library_step_takes_no_more_starts(fresh) -> None:
    app, page = fresh
    _through_libraries(page, app)
    _start_empty(page, app)
    for step in ("apps", "email", "address"):
        _at(page, step)
        page.click(f"{STEP} [data-skip]")
    _at(page, "done")
    with page.expect_navigation(url=f"{app.url}/"):
        page.click(f'{STEP} button[type="submit"]')
    for path, body in (("empty", {"choices": []}), ("plex/scan", {}), ("arr/dry-run", {})):
        answer = page.request.post(
            f"{app.url}/api/setup/import/{path}", data=body, headers={"Origin": app.url}
        )
        assert answer.status == 409, path
        assert answer.json()["error"] == "setup_done"
    # The step opened again offers the one way that can still start.
    page.goto(f"{app.url}/setup/source?single=1")
    page.wait_for_selector('.su-src-card[data-src="arr"]')
    cards = page.locator(".su-src-card").evaluate_all("cards => cards.map(c => c.dataset.src)")
    assert cards == ["arr"]
    assert page.locator(f"{STEP} button.su-next .btn-label").inner_text() == "Done"
