"""Watch straight after signing in, in Chromium and WebKit: it fades in from the sign-in page, which
opted in to the fade, the browser logs nothing, and once in it lets the fade go, so leaving it for
a page that is not opted in logs nothing either, as Chromium did when Watch stayed opted in."""

from __future__ import annotations

import pytest

from mediaman.web.cookies import PLAIN_SESSION_COOKIE
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.test_sign_in_refused import arrival, open_logged

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]


def _sign_in_and_go(context, page, watch_app: WatchApp) -> None:
    """From the sign-in page, signed in, to Watch, as login.js does as a sign-in is sent: opt in,
    leave the note for Watch and go. The form itself would be held up by the attempt limit the
    refusals of other tests use. A page that leaves before it has drawn itself opted in starts no
    fade, so the move waits for that frame."""
    page.goto(watch_app.url + "/login")
    context.add_cookies(
        [
            {
                "name": PLAIN_SESSION_COOKIE,
                "value": watch_app.token("amy"),
                "url": watch_app.url,
                "httpOnly": True,
                "sameSite": "Lax",
            }
        ]
    )
    page.evaluate(
        """async () => {
            const sheet = new CSSStyleSheet();
            sheet.replaceSync('@view-transition { navigation: auto; }');
            document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
            sessionStorage.setItem('mm.arrive', JSON.stringify({t: Date.now(), sky: []}));
            await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            location.href = '/';
        }"""
    )


def _arrive_on_watch(context, page, watch_app: WatchApp) -> dict:
    """Signed in and on Watch, once the fade into it is over: how it came in."""
    _sign_in_and_go(context, page, watch_app)
    page.wait_for_url(watch_app.url + "/")
    return arrival(page, "body:has(.watch-search)")


def test_watch_after_signing_in_fades_in_and_lets_the_fade_go(browser, watch_app: WatchApp):
    context, page, logged = open_logged(browser)

    came = _arrive_on_watch(context, page, watch_app)

    assert logged == []
    assert came == {"how": "faded", "optedIn": False}
    context.close()


@pytest.mark.parametrize(("leave", "title"), [("/history", "Activity"), ("/settings", "Settings")])
def test_leaving_watch_after_signing_in_for_a_page_not_opted_in_logs_no_error(
    browser, watch_app: WatchApp, leave, title
):
    context, page, logged = open_logged(browser)

    _arrive_on_watch(context, page, watch_app)
    page.evaluate("(to) => { setTimeout(() => { location.href = to; }); }", leave)
    page.wait_for_url(watch_app.url + leave)
    # Waited for by its title, as Watch has what arrival() waits on too.
    page.wait_for_function("(t) => document.title.startsWith(t)", arg=title)
    arrival(page, "body")

    assert logged == []
    context.close()


def test_leaving_watch_as_the_fade_into_it_ends_logs_no_error(browser, watch_app: WatchApp):
    context, page, logged = open_logged(browser)
    # Gone in the same task the fade ends in, one step after the opt-in is let go and before the
    # page is drawn again, as a tap that lands then: Chromium must already know it was let go.
    context.add_init_script(
        """
        if (location.pathname === '/') {
            window.addEventListener('pagereveal', (e) => {
                e.viewTransition.finished
                    .then(() => {})
                    .then(() => {
                        location.href = '/history';
                        const until = performance.now() + 500;
                        while (performance.now() < until) { /* no frame meanwhile */ }
                    });
            }, { once: true });
        }"""
    )

    _sign_in_and_go(context, page, watch_app)
    page.wait_for_url(watch_app.url + "/history")
    page.wait_for_function("() => document.title.startsWith('Activity')")
    arrival(page, "body")

    assert logged == []
    context.close()


@pytest.mark.parametrize("after_ms", [0, 50, 150])
def test_leaving_watch_while_it_still_fades_in_after_signing_in_logs_no_error(
    browser, watch_app: WatchApp, after_ms
):
    context, page, logged = open_logged(browser)
    # As a script that sends Watch on as it arrives would: it leaves while the fade in still plays.
    context.add_init_script(
        f"""
        if (location.pathname === '/') {{
            window.addEventListener('pagereveal', () => {{
                setTimeout(() => {{ location.href = '/history'; }}, {after_ms});
            }}, {{ once: true }});
        }}"""
    )

    _sign_in_and_go(context, page, watch_app)
    page.wait_for_url(watch_app.url + "/history")
    page.wait_for_function("() => document.title.startsWith('Activity')")
    arrival(page, "body")

    assert logged == []
    context.close()


_OPTED_IN = "() => document.adoptedStyleSheets.some((s) => [...s.cssRules].some((r) => r.cssText.includes('view-transition')))"


def test_a_move_off_watch_begun_as_it_fades_in_keeps_the_opt_in_until_the_page_stays(
    browser, watch_app: WatchApp
):
    context, page, logged = open_logged(browser)
    # A move that never comes: the answer is a 204, so the page stays.
    context.route("**/nowhere", lambda route: route.fulfill(status=204))
    # The fade is held a frame in while Watch loads (a move begun before then stops it loading),
    # the move begins, and once the page has seen it begin the fade plays to its end at once: so
    # the move is under way as the fade ends, however slow the machine.
    context.add_init_script(
        f"""
        if (location.pathname === '/') {{
            const loaded = new Promise((r) => window.addEventListener('load', r, {{ once: true }}));
            window.addEventListener('pagereveal', (e) => {{
                const t = e.viewTransition;
                let fade = [];
                window.mmOptedInAtEnd = t.ready
                    .then(() => new Promise((r) => requestAnimationFrame(r)))
                    .then(() => {{
                        fade = document.getAnimations().filter((a) =>
                            String(a.effect && a.effect.pseudoElement).startsWith('::view-transition'));
                        window.mmFadeParts = fade.length;
                        fade.forEach((a) => a.pause());
                        return loaded;
                    }})
                    .then(() => {{
                        const begun = new Promise((r) =>
                            window.addEventListener('beforeunload', r, {{ once: true }}));
                        location.href = '/nowhere';
                        return begun;
                    }})
                    .then(() => {{
                        fade.forEach((a) => a.finish());
                        return t.finished;
                    }})
                    .then(() => new Promise((r) => setTimeout(r)))
                    .then({_OPTED_IN});
            }}, {{ once: true }});
        }}"""
    )

    _sign_in_and_go(context, page, watch_app)
    page.wait_for_url(watch_app.url + "/")
    came = arrival(page, "body:has(.watch-search)")
    # Dropped as the fade ends, the opt-in could go just as Chromium readies the move's own fade.
    opted_in_at_end = page.evaluate("window.mmOptedInAtEnd")
    fade_parts = page.evaluate("window.mmFadeParts")
    page.wait_for_function(f"() => !({_OPTED_IN})()", timeout=10000)
    page.evaluate("() => { setTimeout(() => { location.href = '/history'; }); }")
    page.wait_for_url(watch_app.url + "/history")
    page.wait_for_function("() => document.title.startsWith('Activity')")
    arrival(page, "body")

    assert fade_parts > 0
    assert came["how"] == "faded"
    assert opted_in_at_end is True
    assert logged == []
    context.close()
