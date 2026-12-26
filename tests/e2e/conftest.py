"""/tv in real browsers at 1920x1080, against the stand-in server (server.py).

Each test gets its own browser context and TV, paired anew; the server and the browsers are
started once. Run with ``pytest -m e2e tests/e2e`` once ``playwright install chromium webkit`` has
fetched the browsers.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import math
import os
import socket
import subprocess
import sys
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from mediaman.web.cookies import HOST_SESSION_COOKIE
from tests.e2e.server import AT_HOME, pair_tv, polled_number

# Without Playwright, as in the unit tests' job, none of the browser tests is even imported: one
# that imports Playwright at its top would otherwise stop the whole collection.
if importlib.util.find_spec("playwright") is None:
    collect_ignore_glob = ["*"]

ROOT = Path(__file__).resolve().parents[2]
VIEWPORT = {"width": 1920, "height": 1080}

# Empty once the app's focus is on an element drawn whole inside the screen, nothing over it
# hidden; else what keeps it from showing.
FOCUS_HIDDEN_BY = """() => {
  const el = window.TV && TV.focus && TV.focus.current();
  if (!el) return 'no focus';
  const r = el.getBoundingClientRect();
  const at = `${el.className} at ${[r.left, r.top, r.right, r.bottom].map(Math.round)} in ${innerWidth}x${innerHeight}`;
  if (r.width < 1 || r.height < 1) return `nothing drawn: ${at}`;
  if (r.left < 0 || r.top < 0 || r.right > innerWidth || r.bottom > innerHeight) return `off the screen: ${at}`;
  for (let n = el; n; n = n.parentElement) {
    const s = getComputedStyle(n);
    if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) {
      return `hidden by ${n.tagName}.${n.className} (display ${s.display}, visibility ${s.visibility}, opacity ${s.opacity}): ${at}`;
    }
  }
  return '';
}"""


@dataclass
class Server:
    url: str
    data: Path
    people: dict[str, str]

    def escaped(self) -> list[str]:
        """What tried to leave this machine, as the server saw it."""
        return (self.data / "escaped.log").read_text().splitlines()


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    data = tmp_path_factory.mktemp("e2e")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    log = (data / "server.log").open("w")
    proc = subprocess.Popen(
        [sys.executable, "-m", "tests.e2e.server", str(data), str(port)],
        cwd=ROOT,
        env={**_env(), "PYTHONPATH": str(ROOT / "src")},
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(120):
            if proc.poll() is not None:
                break
            # A bare connect: the tests' own name lookup sends every host off this machine.
            with socket.socket() as knock:
                if knock.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.25)
        else:
            pytest.fail("the stand-in server did not come up")
        if proc.poll() is not None:
            pytest.fail("the stand-in server died:\n" + (data / "server.log").read_text()[-3000:])
        yield Server(url, data, json.loads((data / "people.json").read_text()))
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        log.close()


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("MEDIAMAN_")}


# A page takes a press this soon after the one before for the second of a double tap, and what the
# first has brought is not pressed by it (core/dom.js). A person's next press comes later.
_NEXT_PRESS_MS = 450


def _at_a_persons_pace(press):
    """*press*, a page's or a locator's, no sooner after the page's last than a person's next.
    A test of quick presses makes them with ``page.mouse`` or ``page.touchscreen``."""

    @functools.wraps(press)
    def paced(self, *args, **kwargs):
        page = getattr(self, "page", self)
        wait = _NEXT_PRESS_MS - (time.monotonic() - _pressed.get(page, -math.inf)) * 1000
        if wait > 0:
            page.wait_for_timeout(wait)
        try:
            return press(self, *args, **kwargs)
        finally:
            _pressed[page] = time.monotonic()

    return paced


_pressed: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


@pytest.fixture(scope="session")
def playwright():
    from playwright.sync_api import Locator, Page, sync_playwright

    for kind in (Page, Locator):
        for name in ("click", "tap", "check", "uncheck"):
            setattr(kind, name, _at_a_persons_pace(getattr(kind, name)))
    with sync_playwright() as driver:
        yield driver


def pytest_collection_modifyitems(config, items):
    """``--engine`` keeps the browser tests of the engines named; the rest are deselected."""
    engines = config.getoption("--engine")
    if not engines:
        return
    kept, dropped = [], []
    for item in items:
        callspec = getattr(item, "callspec", None)
        engine = callspec.params.get("browser") if callspec else None
        (dropped if engine and engine not in engines else kept).append(item)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = kept


@pytest.fixture(scope="session", params=["chromium", "webkit"])
def browser(request, playwright):
    launched = getattr(playwright, request.param).launch()
    yield launched
    launched.close()


@dataclass
class Tv:
    """One TV's page, and all it did: requests, failures, errors."""

    server: Server
    page: object
    requests: list = field(default_factory=list)
    failed: list = field(default_factory=list)
    errors: list = field(default_factory=list)

    def watch(self, page) -> None:
        self.page = page
        page.on("request", lambda r: self.requests.append(r))
        page.on("response", lambda r: r.status >= 400 and self.failed.append((r.status, r.url)))
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        # A failed load is told as a console error too: those are checked as responses.
        page.on(
            "console",
            lambda m: (
                m.type == "error"
                and not m.text.startswith("Failed to load resource")
                and self.errors.append(m.text)
            ),
        )

    def pair(self, who: str, code: str, number: Callable[[], str]) -> dict:
        headers = {
            "Cookie": f"{HOST_SESSION_COOKIE}={self.server.people[who]}",
            "Origin": self.server.url,
        }
        api = self.page.context.request
        return pair_tv(api, self.server.url, code, headers, number).json()

    def press(self, key: str) -> None:
        self.page.keyboard.press(key)
        # The app moves at the next frame, as a remote's held key comes faster than a TV draws.
        self.page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        self.focus_shown()

    def focus_shown(self) -> None:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

        try:
            self.page.wait_for_function(f"() => !({FOCUS_HIDDEN_BY})()", timeout=3000)
        except PlaywrightTimeoutError:
            raise AssertionError(
                f"the focus is not shown: {self.page.evaluate(FOCUS_HIDDEN_BY)}"
            ) from None

    def focused(self) -> str:
        return self.page.evaluate("() => (TV.focus.current().textContent || '').trim()")

    def settle(self, quiet_ms: int = 600) -> None:
        """Waits until no request has started for *quiet_ms*."""
        seen = -1
        while seen != len(self.requests):
            seen = len(self.requests)
            self.page.wait_for_timeout(quiet_ms)

    def off_server(self) -> list[str]:
        return [
            r.url
            for r in self.requests
            if not r.url.startswith(self.server.url + "/")
            and not r.url.startswith(("data:", "blob:"))
        ]


@pytest.fixture
def unpaired(browser, server):
    """A new TV's page, not yet opened. Whatever the test did, nothing it did may have left this
    machine, nor any script on the page have failed. The TV and whoever pairs it are on one
    network."""
    context = browser.new_context(viewport=VIEWPORT, extra_http_headers=AT_HOME)
    held = Tv(server, None)
    held.watch(context.new_page())
    escaped = len(server.escaped())
    try:
        yield held
        assert held.off_server() == [] and server.escaped()[escaped:] == []
        assert held.errors == []
    finally:
        context.close()


@pytest.fixture
def tv(unpaired, server):
    """A TV amy paired and is chosen on, not yet opened."""
    api = unpaired.page.context.request
    asked = api.post(f"{server.url}/api/tv/device/code", data={}, headers={"X-TV-Token": "new"})
    token = asked.json()["token"]
    number = functools.partial(polled_number, api, server.url, token)
    unpaired.pair("amy", asked.json()["code"], number)
    me = api.get(f"{server.url}/api/tv/device/me", headers={"X-TV-Token": token}).json()
    chosen = api.post(
        f"{server.url}/api/tv/device/viewer",
        data={"user_id": me["people"][0]["id"]},
        headers={"X-TV-Token": token},
    )
    assert chosen.status == 200, chosen.text()
    unpaired.page.add_init_script(f"localStorage.setItem('mm-tv', {json.dumps(token)})")
    return unpaired
