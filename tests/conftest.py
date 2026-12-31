"""Shared test fixtures."""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import sys
import threading
from collections import Counter
from concurrent.futures import Future, wait
from pathlib import Path
from unittest.mock import MagicMock

import bcrypt
import jinja2.defaults
import pytest

from mediaman.web.cookies import HOST_SESSION_COOKIE

# A test's own template environment has no digests; the app's gives each asset its own.
jinja2.defaults.DEFAULT_NAMESPACE.setdefault("asset_v", lambda path: "")


def pytest_addoption(parser):
    parser.addoption(
        "--shard",
        metavar="K/N",
        help="run only the K-th of N even slices of the selected tests (1-based), for CI",
    )
    parser.addoption(
        "--shard-files",
        metavar="K/N",
        help="as --shard, but cut by file before any is loaded, so no slice loads the whole suite",
    )
    parser.addoption(
        "--engine",
        action="append",
        choices=["chromium", "webkit"],
        help="run the browser tests in this engine only (repeatable); every engine when not given",
    )


#: What each browser test file took on a CI machine, by engine, and each NZBGet one, in seconds. A
#: figure gone stale only makes the slices less even: the jobs print what every test took.
_SECONDS = json.loads((Path(__file__).parent / "seconds.json").read_text())
_SECONDS_OF_A_NEW_TEST = 5.0


def _file_and_engine(item) -> tuple[str, str]:
    """As ``_SECONDS`` names them."""
    file = item.path.relative_to(Path(__file__).parent).as_posix()
    callspec = getattr(item, "callspec", None)
    return file, callspec.params.get("browser", "none") if callspec else "none"


def _cut(weights: list[float], n: int) -> list[int]:
    """The slice, from 0, of each of the tests that take *weights*: *n* runs of neighbours that
    take about as long, none of them empty where there are tests enough."""
    total, before = sum(weights), 0.0
    slices: list[int] = []
    for i, weight in enumerate(weights):
        even = int((before + weight / 2) * n / total)
        after_the_last = slices[-1] + 1 if slices else 0
        # So many tests are left that each of the last slices still gets one.
        slices.append(max(min(even, after_the_last, n - 1), n - (len(weights) - i), 0))
        before += weight
    return slices


class _Shard:
    """Keeps the K-th of N runs of neighbouring tests, so N runs together run each test once.
    Neighbours share what their file starts, such as an app, which few slices then start."""

    def __init__(self, k: int, n: int) -> None:
        self.k, self.n = k, n

    # Last, so the slices are cut from what -m and -k left, not from everything collected.
    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        of = [_file_and_engine(item) for item in items]
        tests = Counter(of)
        weights = [
            _SECONDS[file][engine] / tests[file, engine]
            if engine in _SECONDS.get(file, {})
            else _SECONDS_OF_A_NEW_TEST
            for file, engine in of
        ]
        slices = _cut(weights, self.n)
        dropped = [item for item, at in zip(items, slices, strict=True) if at != self.k - 1]
        kept = [item for item, at in zip(items, slices, strict=True) if at == self.k - 1]
        if dropped:
            config.hook.pytest_deselected(items=dropped)
        items[:] = kept


# What a file costs is told by its size, but for these: about how many seconds of one processor
# each takes on a CI machine, and how many bytes of any other file take a second.
_SLOW_FILES = {
    "integration/test_disks_flow.py": 1000,
    "unit/test_imports_alone.py": 190,
    "unit/domain/engine/search/test_few.py": 80,
    "unit/domain/engine/search/test_further.py": 70,
    "unit/domain/engine/test_right_copy_for_a_foreign_file.py": 55,
    "unit/domain/engine/search/test_everyday_weekly.py": 35,
}
_BYTES_A_SECOND = 3500


def _file_shards(sizes: dict[Path, int], n: int) -> list[set[Path]]:
    """The files in *n* slices of about the same cost: the largest first, each to the slice that
    holds the least so far. The same on every machine that has the same files."""
    shards: list[set[Path]] = [set() for _ in range(n)]
    held = [0] * n
    for path in sorted(sizes, key=lambda p: (-sizes[p], p.as_posix())):
        least = held.index(min(held))
        shards[least].add(path)
        held[least] += sizes[path]
    return shards


class _FileShard:
    """Leaves the other slices' test files unread. A file in no slice is read in each of them."""

    def __init__(self, k: int, n: int, tests: Path) -> None:
        # The browser tests and those beside NZBGet have jobs of their own, cut by --shard.
        apart = (tests / "e2e", tests / "nzbget")
        sizes = {
            path: max(
                path.stat().st_size,
                _BYTES_A_SECOND * _SLOW_FILES.get(path.relative_to(tests).as_posix(), 0),
            )
            for path in tests.rglob("test_*.py")
            if not any(path.is_relative_to(folder) for folder in apart)
        }
        shards = _file_shards(sizes, n)
        self.others = set().union(*shards) - shards[k - 1]

    def pytest_ignore_collect(self, collection_path: Path) -> bool | None:
        return True if collection_path in self.others else None


def _parse_shard(value: str) -> tuple[int, int]:
    k, sep, n = value.partition("/")
    if not (sep and k.isdigit() and n.isdigit() and 1 <= int(k) <= int(n)):
        raise pytest.UsageError(f"a shard is K/N with 1 <= K <= N, not {value!r}")
    return int(k), int(n)


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "real_bcrypt_cost: hash passwords at the production bcrypt cost"
    )
    shard = config.getoption("--shard")
    if shard:
        config.pluginmanager.register(_Shard(*_parse_shard(shard)), "shard")
    files = config.getoption("--shard-files")
    if files:
        tests = Path(__file__).resolve().parent
        config.pluginmanager.register(_FileShard(*_parse_shard(files), tests), "shard-files")


_CHEAP_DUMMY_HASH = bcrypt.hashpw(b"dummy", bcrypt.gensalt(rounds=4))


@pytest.fixture(autouse=True)
def _cheap_bcrypt(request, monkeypatch):
    """Hash new passwords at bcrypt's lowest cost: the production cost takes about 0.2 s a hash,
    and most tests make a user. A test of the production cost asks for it with
    ``@pytest.mark.real_bcrypt_cost``."""
    if request.node.get_closest_marker("real_bcrypt_cost"):
        return
    monkeypatch.setattr("mediaman.domain.auth.password_hash._user_crud.BCRYPT_ROUNDS", 4)
    monkeypatch.setattr("mediaman.domain.auth.password_hash._change_password.BCRYPT_ROUNDS", 4)
    # Checked against for every unknown or locked-out user, so its cost is paid on each try.
    monkeypatch.setattr(
        "mediaman.domain.auth._password_hash_helpers._DUMMY_HASH", _CHEAP_DUMMY_HASH
    )


@pytest.fixture(autouse=True)
def _no_secret_keys_from_the_shell(monkeypatch):
    """A key file or old key exported in the developer's shell must not reach a test.

    Tests that set ``MEDIAMAN_SECRET_KEY`` would otherwise fail on "both are set",
    or load an old key they did not ask for.
    """
    for name in (
        "MEDIAMAN_SECRET_KEY_FILE",
        "MEDIAMAN_SECRET_KEY_PREVIOUS",
        "MEDIAMAN_SECRET_KEY_PREVIOUS_FILE",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _reset_rate_limiters():
    """Reset every live RateLimiter before each test.

    Module-level limiters (e.g. ``_KEEP_GET_LIMITER``) persist for the
    lifetime of the worker process.  Under ``pytest -n auto`` the order in
    which tests run within a worker is non-deterministic, so accumulated
    attempts from earlier tests can push a limiter over its cap and cause
    the next test to receive 429 instead of the expected status.

    ``reset_all_limiters()`` drains every registered instance's bucket in
    one call — no need to enumerate individual route modules.  The IP-
    resolver LRU caches are cleared too for good measure.
    """
    try:
        from mediaman.platform.rate_limit import reset_all_limiters
        from mediaman.platform.rate_limit.ip_resolver import clear_cache
    except Exception:  # rationale: import may fail in minimal test envs where the package is not fully installed; yield a no-op rather than breaking every test
        yield
        return
    reset_all_limiters()
    clear_cache()
    yield
    reset_all_limiters()
    clear_cache()


@pytest.fixture(autouse=True)
def _no_previous_secret_key():
    """Start and end each test with no previous ``MEDIAMAN_SECRET_KEY`` accepted.

    The previous key is process-wide (set once at startup), so one left by a
    test, or by an app lifespan a test ran, would quietly widen what every
    later test in the worker accepts.
    """
    from mediaman.platform.crypto import set_previous_secret_key

    set_previous_secret_key(None)
    yield
    set_previous_secret_key(None)


def _fake_getaddrinfo(host, port, *args, **kwargs):
    """Every hostname resolves to a benign public IP.

    The SSRF guard refuses hostnames that fail DNS resolution, and tests run without network.
    Tests that want to check the guard's resolution logic itself monkeypatch this.
    """
    return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))]


#: Connections and datagrams out of this machine that were refused and no test was failed for yet.
_tried_network: list[object] = []


def _is_outside(sock: socket.socket, address: object) -> bool:
    if sock.family not in (socket.AF_INET, socket.AF_INET6) or not isinstance(address, tuple):
        return False
    host = str(address[0])
    if host in ("", "localhost"):
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True


_real_start = threading.Thread.start


def _noting_start(thread: threading.Thread) -> None:
    # A thread may outlive its test: what it then tries is failed in another one.
    caller = sys._getframe(1)
    thread._began_at = (  # type: ignore[attr-defined]
        f"{caller.f_code.co_filename}:{caller.f_lineno}, during"
        f" {os.environ.get('PYTEST_CURRENT_TEST')}"
    )
    _real_start(thread)


class _Tried(tuple):
    """A refused address that says which thread tried it; equal to the address itself."""

    def __new__(cls, address):
        tried = super().__new__(cls, address)
        thread = threading.current_thread()
        started = getattr(thread, "_began_at", None)
        tried.by = f"thread {thread.name!r}" + (f" started at {started}" if started else "")
        return tried

    def __repr__(self) -> str:
        return f"{tuple.__repr__(self)} by {self.by}"


def _guarded(real):
    def send(self, *args):
        # The address is the last argument of each of them, or left out of sendmsg.
        if args and _is_outside(self, args[-1]):
            _tried_network.append(_Tried(args[-1]))
            raise ConnectionRefusedError(f"the network is off in tests: {args[-1]}")
        return real(self, *args)

    return send


# Once, here, and not by a fixture: no thread that outlives its test, fixture of a wider scope or
# monkeypatch.undo() runs without it.
socket.getaddrinfo = _fake_getaddrinfo
for _name in ("connect", "connect_ex", "sendto", "sendmsg"):
    setattr(socket.socket, _name, _guarded(getattr(socket.socket, _name)))
threading.Thread.start = _noting_start  # type: ignore[method-assign]
# It connects without Python's sockets; without it uvicorn and asyncio use those.
sys.modules["uvloop"] = None
# The download engine is on unless told otherwise, and no test starts one without asking.
os.environ["MEDIAMAN_ENGINE"] = "off"


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    """Give every test the fake DNS, whatever the one before it left: the app's DNS pin keeps a
    resolver it finds in place of its own."""
    pinning = sys.modules.get("mediaman.platform.http.dns_pinning")
    if pinning is None:
        socket.getaddrinfo = _fake_getaddrinfo
        return
    pinning._ORIG_GETADDRINFO = _fake_getaddrinfo
    socket.getaddrinfo = pinning._patched_getaddrinfo


def _fail_if_tried() -> None:
    tried = []
    # One at a time, so that what a thread adds meanwhile is not lost.
    while _tried_network:
        tried.append(_tried_network.pop(0))
    if tried:
        pytest.fail(f"a test tried the network: {tried}")


@pytest.fixture(autouse=True, scope="session")
def _no_network_after_the_last_test():
    yield
    _fail_if_tried()


@pytest.fixture(autouse=True)
def _no_network():
    """Fail the test that tried the network: code under test may swallow the refusal."""
    yield _tried_network
    _fail_if_tried()


@pytest.fixture(autouse=True)
def _clear_scanner_runner_caches():
    """Reset module-level scanner caches between tests.

    The runner caches a constructed ``PlexClient`` keyed on the stored
    Plex settings hash so the hot ``run_library_sync`` path doesn't
    rebuild it every 30 minutes. In tests, that cache leaks across
    cases (e.g. test 1 builds a real client; test 2 patches
    ``_build_plex`` to raise but the cached client from test 1 short-
    circuits the patch). Always-clear is the safest default.
    """
    try:
        from mediaman.domain.library.scanner.runner import _reset_plex_client_cache
    except Exception:
        yield
        return
    _reset_plex_client_cache()
    yield
    _reset_plex_client_cache()


#: The modules that keep disk reads for the process.
_READ_DISKS = (
    "mediaman.platform.storage.disk_reads",
    "mediaman.domain.engine.importing.watcher",
    "mediaman.domain.engine.importing.workers",
    "mediaman.domain.engine.live.unwritten",
    "mediaman.domain.engine.search.space",
    "mediaman.domain.eviction.run",
)


@pytest.fixture(autouse=True)
def _no_scan_left_running(monkeypatch):
    """A scan one test began and never ended must not refuse the next test's."""
    monkeypatch.setattr("mediaman.platform.db.connection._running_scan", None)


@pytest.fixture(autouse=True)
def _reset_disk_reads():
    """A folder that failed in one test must not be reported failed, unread, in the next."""
    from mediaman.platform.storage import disk_reads

    for name in _READ_DISKS:
        # Only what is loaded already: some tests check that none of the engine is.
        for reads in vars(sys.modules.get(name, disk_reads)).values():
            if isinstance(reads, disk_reads.DiskReads):
                reads.reset()


@pytest.fixture(autouse=True)
def _rebuild_the_queue_each_poll(monkeypatch):
    """A test changes what the engine says between two polls; the queue is not held over them."""
    monkeypatch.setattr("mediaman.domain.downloads.titles.HOLD_S", 0.0)


@pytest.fixture(autouse=True)
def _forget_what_titles_read():
    """What one test's title read of its Plex answers no other test."""
    if read := sys.modules.get("mediaman.web.routes.watch.catalog_api"):
        read._just_read.clear()


@pytest.fixture(autouse=True)
def _reset_download_strips():
    """What one test's downloads read left in the shared strips must not answer the next test's."""
    from mediaman.domain.downloads import strip, titles

    strip.shared.__init__()
    titles.reset()
    yield
    strip.shared.__init__()
    titles.reset()


@pytest.fixture(autouse=True)
def _reset_notification_claims_ending():
    """A test that ends the claims must not stop the next test's tick from claiming."""
    from mediaman.domain.downloads import _notification_claims

    _notification_claims._ending.clear()
    yield
    _notification_claims._ending.clear()


@pytest.fixture(autouse=True)
def _reset_secure_cookie_override():
    """A test's ``MEDIAMAN_FORCE_SECURE_COOKIES`` must not decide the next one's Secure flag.

    The override is read once and cached, so a value set under one test's monkeypatch would
    outlive it.
    """
    from mediaman.web.cookies import _secure_cookie_override

    _secure_cookie_override.cache_clear()
    yield
    _secure_cookie_override.cache_clear()


@pytest.fixture(autouse=True)
def _reset_scrubbed_secrets():
    """A secret one test registers must not be masked in the log of the next."""
    from mediaman.shared import scrub_filter

    root = scrub_filter._root_filter
    secrets = list(root._secrets) if root else []
    yield
    if (root := scrub_filter._root_filter) is not None:
        root._secrets[:] = secrets


@pytest.fixture(autouse=True)
def _reset_db_connection_state():
    """Drop any thread-local DB connection registered by the previous test.

    ``set_connection`` writes module-level globals
    (``_owning_conn``/``_owning_thread``) and a thread-local
    ``_thread_local.conn``. Without an explicit reset between tests, a
    connection bound to a SQLite file from test A keeps responding to
    ``get_db()`` calls from test B — and because pytest's tmp_path
    fixtures change the file underneath, the stale handle silently
    returns rows from the wrong DB.
    """
    yield
    try:
        from mediaman.platform.db import reset_connection
    except Exception:
        return
    reset_connection()


class _FakeHTTPSession:
    """Captures HTTP calls for tests that would otherwise patch ``requests.get/post/...``.

    Install via the ``fake_http`` fixture. Tests configure queued
    responses (one per verb or per call) and assert on the captured
    arguments afterwards.
    """

    def __init__(self):
        self.calls = []  # list of (method, url, kwargs)
        self._responses = {"GET": [], "POST": [], "PUT": [], "DELETE": []}
        self._default = None
        self._raising = {"GET": None, "POST": None, "PUT": None, "DELETE": None}

    def queue(self, method: str, response) -> None:
        self._responses[method.upper()].append(response)

    def default(self, response) -> None:
        self._default = response

    def raise_on(self, method: str, exc: BaseException) -> None:
        self._raising[method.upper()] = exc

    def handler(self, fn) -> None:
        """Install a callable ``fn(method, url, **kwargs)`` that returns a response or raises."""
        self._handler = fn

    _handler = None

    def request(self, method, url, **kwargs):  # matches requests.Session.request
        self.calls.append((method.upper(), url, kwargs))
        if self._handler is not None:
            return self._handler(method.upper(), url, **kwargs)
        exc = self._raising.get(method.upper())
        if exc is not None:
            raise exc
        bucket = self._responses.get(method.upper(), [])
        if bucket:
            return bucket.pop(0)
        if self._default is not None:
            return self._default
        raise AssertionError(f"No response queued for {method} {url} in test")


def _fake_response(*, status=200, json_data=None, text="", content=None, headers=None):
    """Return a MagicMock shaped like a ``requests.Response``."""
    resp = MagicMock()
    resp.status_code = status
    resp.ok = 200 <= status < 400
    resp.headers = headers or {}
    if content is None:
        if json_data is not None:
            import json as _j

            content = _j.dumps(json_data).encode()
        else:
            content = text.encode() if isinstance(text, str) else (text or b"")
    resp.content = content
    resp.iter_content = lambda chunk_size=65536: iter([content])
    resp.json = lambda: (
        json_data if json_data is not None else __import__("json").loads(content.decode())
    )
    resp.close = MagicMock()
    resp.url = ""
    return resp


@pytest.fixture
def fake_http(monkeypatch):
    """Patch the ``SafeHTTPClient`` transport for a single test.

    Returns a ``_FakeHTTPSession``. Tests queue responses per verb
    (``fh.queue('GET', _fake_response(...))``) or set a default
    (``fh.default(...)``). The underlying ``_dispatch`` helper is
    monkey-patched to route through the fake, so every outbound call
    from any SafeHTTPClient in-process is captured.
    """
    # rationale: submodule object needed to monkeypatch _dispatch; not re-exported from infra top-level
    from mediaman.platform.http.client import _core as http_core

    fh = _FakeHTTPSession()

    def fake_dispatch(caller, method, url, **kwargs):
        return fh.request(method, url, **kwargs)

    monkeypatch.setattr(http_core, "_dispatch", fake_dispatch)
    return fh


# Expose the response helper as a fixture too so tests can build
# responses without importing from conftest.
@pytest.fixture
def fake_response():
    return _fake_response


@pytest.fixture
def tmp_data_dir(tmp_path):
    """Provide a temporary data directory."""
    return tmp_path


@pytest.fixture
def db_path(tmp_data_dir):
    """Provide a temporary database path."""
    return tmp_data_dir / "mediaman.db"


@pytest.fixture
def secret_key():
    """Provide a strong test secret key (64 hex chars, ~256 bits).

    Deterministic so tests get reproducible HMAC outputs; passes the
    entropy check in ``mediaman.config``.
    """
    return "0123456789abcdef" * 4  # 64 hex chars, 16 unique, test-stable


@pytest.fixture
def conn(db_path):
    """Open and initialise a fresh DB for the test, yield, then close.

    Most web tests open a DB, register it, run a few requests, and need
    a clean teardown. The autouse ``_reset_db_connection_state`` fixture
    above clears the global registration; this fixture is responsible
    for the connection lifecycle within one test.
    """
    from mediaman.platform.db import init_db

    connection = init_db(str(db_path))
    yield connection
    connection.close()


@pytest.fixture
def app_factory(secret_key):
    """Build a minimal FastAPI app wired to a test DB.

    Usage::

        def test_x(app_factory, conn):
            app = app_factory(my_router, conn=conn)
            ...

    The returned app has ``state.config`` and ``state.db`` populated;
    the module-level ``set_connection`` is also called so route handlers
    that reach for ``get_db()`` see *conn*. Pass extra ``state_extras``
    when a route needs more (e.g. ``db_path`` for backup-style routes,
    or ``templates`` for routes that render HTML).
    """
    from fastapi import APIRouter, FastAPI

    from mediaman.config import Config
    from mediaman.platform.db import set_connection

    def _build(
        *routers: APIRouter,
        conn,
        state_extras: dict[str, object] | None = None,
    ) -> FastAPI:
        app = FastAPI()
        for router in routers:
            app.include_router(router)
        app.state.config = Config(secret_key=secret_key)
        app.state.db = conn
        for key, value in (state_extras or {}).items():
            setattr(app.state, key, value)
        set_connection(conn)
        return app

    return _build


@pytest.fixture
def templates_stub():
    """Return a mock Jinja2 Templates object that echoes the rendering context
    as JSON rather than rendering a real HTML template.

    Routes under test call ``templates.TemplateResponse(request, name, ctx)``.
    The stub serialises *ctx* to JSON (with ``default=str`` for non-serialisable
    values such as SQLite ``Row`` objects) and returns it as an ``HTMLResponse``.
    Tests can then call ``resp.json()`` to assert on individual context keys.

    Usage::

        def test_x(app_factory, conn, templates_stub):
            app = app_factory(my_router, conn=conn, state_extras={"templates": templates_stub})
            ...
    """
    import json as _json

    from fastapi.responses import HTMLResponse

    stub = MagicMock()

    def _fake_template_response(request, template_name, ctx):
        return HTMLResponse(_json.dumps(ctx, default=str), status_code=200)

    stub.TemplateResponse.side_effect = _fake_template_response
    return stub


@pytest.fixture
def authed_client():
    """Build a `TestClient` whose cookies carry a fresh admin session.

    Usage::

        def test_x(app_factory, authed_client, conn):
            app = app_factory(some_router, conn=conn)
            client = authed_client(app, conn)
            resp = client.get("/api/something")

    With ``with_reauth=True`` an additional reauth ticket is minted and
    attached as the ``reauth`` cookie — needed by the small set of routes
    that are sticky-reauth-gated (settings writes, user mutations).
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from mediaman.domain.auth.password_hash import create_user
    from mediaman.domain.auth.session_store import create_session

    def _build(
        app: FastAPI,
        conn,
        *,
        username: str = "admin",
        password: str = "password1234",
        with_reauth: bool = False,
    ) -> TestClient:
        create_user(conn, username, password, enforce_policy=False)
        token = create_session(conn, username)
        if with_reauth:
            from mediaman.domain.auth.reauth import grant_recent_reauth

            grant_recent_reauth(conn, token, username)
        client = TestClient(app, raise_server_exceptions=True)
        client.cookies.set(HOST_SESSION_COOKIE, token)
        return client

    return _build


@pytest.fixture
def viewer_client():
    """Build a `TestClient` whose cookies carry a fresh session for a viewer.

    Usage::

        def test_x(viewer_client, conn):
            client = viewer_client(app, conn)
            resp = client.get("/watch")

    Build *app* with ``mediaman.main.create_app`` when the test relies on
    the viewer guard: ``app_factory`` apps carry no middleware.
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from mediaman.domain.auth.password_hash import create_user
    from mediaman.domain.auth.session_store import create_session

    def _build(
        app: FastAPI,
        conn,
        *,
        username: str = "viewer",
        password: str = "password1234",
    ) -> TestClient:
        create_user(conn, username, password, enforce_policy=False, role="viewer")
        token = create_session(conn, username)
        client = TestClient(app, raise_server_exceptions=True)
        client.cookies.set(HOST_SESSION_COOKIE, token)
        return client

    return _build


@pytest.fixture
def guarded_app(conn):
    """The real app from ``create_app`` with every route replaced by a recorder.

    Returns ``(app, reached)``. The full middleware stack runs; a request
    that gets past it is answered 204 by the recorder instead of the route,
    and ``reached`` gets ``(method, path, request.state.user_role)``. A
    request missing from ``reached`` was stopped by a middleware, so no
    route handler ran for it.
    """
    from starlette.middleware import Middleware
    from starlette.responses import Response

    from mediaman.main import create_app
    from mediaman.platform.db import set_connection

    reached: list[tuple[str, str, str | None]] = []

    class _Recorder:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http":
                await self.app(scope, receive, send)
                return
            role = scope.get("state", {}).get("user_role")
            reached.append((scope["method"], scope["path"], role))
            await Response(status_code=204)(scope, receive, send)

    set_connection(conn)
    app = create_app()
    # The last user middleware is the innermost, so the recorder sits just
    # above the router.
    app.user_middleware.append(Middleware(_Recorder))
    return app, reached


@pytest.fixture
def freezer():
    """Freeze ``datetime.now`` (and the stdlib ``time`` family) at a fixed UTC
    instant. Advance the clock with ``freezer.tick(delta)`` — ``delta`` is a
    positional ``timedelta`` or a float of seconds (freezegun's signature),
    not a keyword argument.

    Usage::

        from datetime import timedelta

        def test_lockout_releases_after_window(freezer):
            ...  # initial state
            freezer.tick(timedelta(seconds=601))  # past the 10-minute window
            ...  # post-window state

    Prefer this over reaching for ``datetime.now(UTC)`` directly: tests that
    depend on the wall clock are flaky on slow CI runners and unprovable.
    """
    from freezegun import freeze_time

    # pytest's own clock stays real, so --durations reports what a test took.
    with freeze_time("2026-05-01T12:00:00+00:00", ignore=["_pytest.timing"]) as frozen:
        yield frozen


@pytest.fixture(autouse=True)
def _reset_download_status_cache():
    """Empty the download status cache before each test.

    The cache is process-wide with a 2.5 s TTL keyed on (service, tmdb_id,
    key fingerprint), so an earlier test on the same worker polling the same
    title would otherwise serve its stale item to the next one.
    """
    from mediaman.web.routes.download.status import _reset_status_cache_for_tests

    _reset_status_cache_for_tests()


@pytest.fixture(autouse=True)
def _reset_notification_backoff():
    """A row id backed off in one test must not hold back the same id in the next.

    Rows are numbered from 1 in every test database, and the backoff is kept per
    row id in this process, so an earlier test on the same worker would skip the row.
    """
    from mediaman.domain.downloads._notification_backoff import _backoff_state

    _backoff_state.clear()
    yield
    _backoff_state.clear()


@pytest.fixture(autouse=True)
def _reset_disk_cache(monkeypatch):
    """Start every test with no disk cache root and no in-flight or failed fetches.

    ``create_app`` points the cache at the test's data dir and a failed fetch
    is remembered for a backoff; both are process-wide, so without this an
    earlier test on the same worker decides what a later one reads. What a test has fetched in
    the background ends with it, for the same reason: a subtitle still being read, by then with
    the machine's own ffmpeg, takes the place of one the next test reads.
    """
    from mediaman.platform.storage import disk_cache

    begun: list[Future] = []
    executor = disk_cache._executor

    class Noted:
        def __init__(self, store):
            self.pool = executor(store)

        def submit(self, run):
            begun.append(self.pool.submit(run))

    monkeypatch.setattr(disk_cache, "_executor", Noted)
    monkeypatch.setattr(disk_cache, "_root", None)
    monkeypatch.setattr(disk_cache, "_failed", {})
    monkeypatch.setattr(disk_cache, "_inflight", {})
    monkeypatch.setattr(disk_cache, "_queued", set())
    yield
    wait(begun, timeout=10)


@pytest.fixture(autouse=True)
def _reset_tmdb_gate():
    """TMDB failing in one test must not keep the next from asking it."""
    from mediaman.domain.library.catalog._gate import gate

    gate.reset()
