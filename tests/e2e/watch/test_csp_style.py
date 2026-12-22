"""No page draws a style its Content Security Policy refuses, in Chromium and WebKit.

A browser's own ``securitypolicyviolation`` event is what counts. Playwright's WebKit puts a style
into the page for each screenshot it takes, which WebKit logs and reports as a refused stylesheet:
that is the tool's, so these tests take none.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_LISTEN = """() => {
  window.__refused = [];
  document.addEventListener('securitypolicyviolation', (e) => {
    window.__refused.push(e.violatedDirective + ' ' + e.blockedURI + ' ' + e.sourceFile + ':' + e.lineNumber);
  });
}"""

PAGES = ["/", "/all/library", "/history", "/profile", "/storage", "/settings", "/tv"]


def _refused(page: Any) -> list[str]:
    return list(page.evaluate("() => window.__refused"))


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_no_page_has_a_style_its_policy_refuses(browser: Any, watch_state: WatchApp) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy")
    )
    context.add_init_script(f"({_LISTEN})()")
    refused: dict[str, list[str]] = {}
    try:
        for path in PAGES:
            page = context.new_page()
            page.goto(f"{watch_state.url}{path}")
            capture.settle(page)
            refused[path] = _refused(page)
            page.close()
    finally:
        context.close()
    assert {path: found for path, found in refused.items() if found} == {}


@pytest.mark.parametrize("watch_state", ["no_mail"], indirect=True)
def test_the_email_prompt_has_no_style_its_policy_refuses(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("bob")
    )
    context.add_init_script(f"({_LISTEN})()")
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        page.wait_for_selector("#email-prompt:not([hidden])")
        capture.settle(page)
        assert _refused(page) == []
    finally:
        context.close()
