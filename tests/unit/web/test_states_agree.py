"""What each page says of one title as it goes through its states: its card, its title page and
the `now` that page reads again, the asked row, Downloads, the header's chip, the TV and the
emailed link's status never tell two different things."""

# ruff: noqa: F811 - the fixtures shared from the TV's and Watch's tests are taken as arguments

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import card_words, strip, titles
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    NO_ROOM,
    Asks,
    EpisodeRef,
    KeptCopy,
    QueueItem,
    QueueStatus,
    Release,
    TitleKey,
)
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.importing.run import DISK_AWAY
from mediaman.domain.eviction.orders import Order, Ordered, save_orders
from mediaman.domain.library import catalog
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import downloads_act, tv_app
from mediaman.web.routes.download.status._engine import engine_status
from mediaman.web.routes.downloads import router as downloads_router
from mediaman.web.routes.watch import (
    asked_api,
    catalog_api,
    languages_api,
    library_row_api,
    manage_api,
    title_now,
)
from tests.helpers.factories import (
    insert_admin_user,
    insert_download_notification,
    insert_media_item,
)
from tests.helpers.node_batch import run_node
from tests.unit.web.test_tv_app_routes import (  # noqa: F401 - fixtures
    amy,
    app,
    bob,
    clock,
    device_app,
    home,
    lookups,
    person,
    plex,
    tv,
)
from tests.unit.web.watch.test_watch_catalog_api import _fresh_memo, tmdb  # noqa: F401 - fixtures

FILM, SHOW = TitleKey("movie", 501), TitleKey("tv", 601)
NAMES = {FILM: "Paper Lanterns", SHOW: "Salt Road"}
EPISODES = frozenset(EpisodeRef(1, n) for n in (1, 2, 3))

#: What a person takes from each word a page's data may hold. "partial" says some of a show is
#: here, and nothing of the rest, which its seasons say.
MEANS = {
    None: "off", "evicted": "off", "stopped": "off", "not_asked": "off",
    "queued": "waits", "searching": "waits", "asked": "waits", "wanted": "waits", "paused": "waits",
    "downloading": "comes", "needs_attention": "stuck", "waiting_for_space": "no room",
    "stuck": "waits", "given_up": "waits",
    "in_library": "here", "held": "here", "ready": "here", "arriving": "here",
    "partial": None,
}  # fmt: skip


class World:
    def __init__(self, conn, fake: FakeEngine, key: TitleKey) -> None:
        self.conn, self.fake, self.key = conn, fake, key
        self.want = EPISODES if key.kind == "tv" else frozenset()
        self._made = 0
        fake.add_title(key)

    def release(self) -> Release:
        """Another release of what is wanted of it."""
        self._made += 1
        guid = f"g{self._made}"
        return Release(
            self.key, guid, 1, "Indexer A", f"Release.{guid}", "WEBDL-1080p", 6_000, 1,
            episodes=tuple(sorted(self.want)),
        )  # fmt: skip

    def grab(self) -> str:
        release = self.release()
        self.fake.offer(release)
        return self.fake.grab(release)

    def record(self, action: str, detail: str = "") -> int:
        media = "77"
        if action == "re_downloaded":
            media = "tvdb:9701:s1" if self.key.kind == "tv" else f"tmdb:{self.key.tmdb_id}"
        return log_audit(self.conn, media, action, detail)


def _searching(w: World) -> None: ...


def _queued(w: World) -> None:
    w.grab()


def _downloading(w: World) -> None:
    w.fake.progress(w.grab(), 3_000)


def _no_room(w: World) -> None:
    w.fake.hold(w.grab(), NO_ROOM)
    w.conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, for_title, updated_at)"
        " VALUES ('/library', 'making_room', ?, '2026-01-01')",
        (NAMES[w.key],),
    )


def _held(w: World) -> None:
    w.fake.hold(w.grab(), "NZBGet did not unpack this download")


def _in_doubt(w: World) -> None:
    w.fake.fail_in_doubt(w.grab(), "a.mkv", "its name says Paper Lanterns (1998)")


def _disk_away(w: World) -> None:
    w.fake.hold(w.grab(), DISK_AWAY)


def _paused(w: World) -> None:
    w.fake.pause(w.grab())


def _each(first: Callable[[World], None], second: Callable[[World], None]):
    """Two downloads of one show at once, of an episode each."""

    def go(w: World) -> None:
        for number, step in enumerate((first, second), 1):
            w.want = frozenset({EpisodeRef(1, number)})
            step(w)

    return go


def _failed(w: World) -> None:
    w.fake.fail(w.grab(), "unpack failed")


def _in_library(w: World) -> None:
    w.fake.finish(w.grab())


def _given_up(w: World) -> None:
    w.fake.set_wanted(w.key, False)


def _evicted(w: World) -> None:
    w.fake.finish(w.grab())
    w.fake.forget_files(w.key)
    tv = w.key.kind == "tv"
    record_deleted_media(
        w.conn, w.record("evicted", "for:Quiet Engines"),
        media_type="tv_season" if tv else "movie", tmdb_id=w.key.tmdb_id,
        tvdb_id=9701 if tv else None, season_number=1 if tv else None, title=NAMES[w.key],
    )  # fmt: skip


def _asked_again(w: World) -> None:
    _evicted(w)
    w.fake.set_wanted(w.key, True)
    w.record("re_downloaded", "Re-downloaded")
    insert_download_notification(
        w.conn, title=NAMES[w.key], tmdb_id=w.key.tmdb_id, username="amy", email="a@example.com",
        created_at=now_utc() + timedelta(seconds=1), notified=1,
        media_type=w.key.kind, service="sonarr" if w.key.kind == "tv" else "radarr",
    )  # fmt: skip


def _then(first: Callable[[World], None], *more: Callable[[World], None]):
    def go(w: World) -> None:
        for step in (first, *more):
            step(w)

    return go


def _kept(w: World) -> None:
    """A first download failed and is kept for a video nobody could place."""
    w.fake.fail_unplaced(w.grab())


def _first_episode(w: World) -> None:
    w.want = frozenset({EpisodeRef(1, 1)})
    w.fake.finish(w.grab())
    w.want = EPISODES - w.want


def _rest_stopped(w: World) -> None:
    w.fake.set_episodes_wanted(w.key, w.want, False)


STATES = {
    "searching": (_searching, "waits"),
    "queued": (_queued, "waits"),
    "downloading": (_downloading, "comes"),
    "waiting-for-room": (_no_room, "no room"),
    "held": (_held, "stuck"),
    "in-doubt": (_in_doubt, "stuck"),
    "paused": (_paused, "waits"),
    "disk-away": (_disk_away, "stuck"),
    "failed": (_failed, "waits"),
    "given-up": (_given_up, "off"),
    "in-library": (_in_library, "here"),
}
AFTER = {
    "evicted": (_evicted, "off"),
    "asked-again": (_asked_again, "waits"),
    "asked-again-downloading": (_then(_asked_again, _downloading), "comes"),
    "asked-again-given-up": (_then(_asked_again, _given_up), "off"),
}
BESIDE_KEPT = {f"kept-beside-{k}": (_then(_kept, go), word) for k, (go, word) in STATES.items()}
PARTLY = {
    f"partly-here-{k}": (_then(_first_episode, go), word)
    for k, (go, word) in STATES.items()
    if k != "given-up"
} | {"partly-here-rest-stopped": (_then(_first_episode, _rest_stopped), "here")}
EVERY = STATES | BESIDE_KEPT | AFTER
TOGETHER = {
    "downloading-beside-held": (_each(_held, _downloading), "comes"),
    "downloading-beside-no-room": (_each(_no_room, _downloading), "comes"),
    "held-beside-queued": (_each(_queued, _held), "stuck"),
    "held-beside-paused": (_each(_paused, _held), "stuck"),
    "no-room-beside-paused": (_each(_paused, _no_room), "no room"),
    "paused-beside-queued": (_each(_queued, _paused), "waits"),
}


@pytest.fixture
def fake(monkeypatch, tmdb):
    engine = FakeEngine(now=now_utc())
    engine.know_movie(FILM.tmdb_id, NAMES[FILM], year=2024)
    past = now_utc().date() - timedelta(days=30)
    engine.know_show(SHOW.tmdb_id, NAMES[SHOW], tvdb_id=9701, seasons={1: [past] * 3})
    tmdb.detail[FILM.tmdb_id] = {"id": FILM.tmdb_id, "title": NAMES[FILM]}
    tmdb.detail[SHOW.tmdb_id] = {
        "id": SHOW.tmdb_id,
        "name": NAMES[SHOW],
        "seasons": [{"season_number": 1, "episode_count": 3, "air_date": past.isoformat()}],
    }
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    return engine


@pytest.fixture
def pages(app_factory, conn, home, amy):
    """A client of the web's pages as the admin, and as amy, whose request it is."""
    insert_admin_user(conn, username="alex", role="admin")
    web = app_factory(
        catalog_api.router, title_now.router, asked_api.router, downloads_router,
        downloads_act.router, manage_api.router, library_row_api.router, conn=conn,
    )  # fmt: skip

    def client(name: str) -> TestClient:
        made = TestClient(web)
        made.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return made

    return client


def _of_now(now: dict, kind: str) -> str | None:
    """What `now` says of the film, or of the show's one season."""
    if kind == "movie":
        item = now["item"]
        if item:
            return "arriving" if item.get("arriving") else item["state"]
        return "evicted" if now["evicted"] else None
    (season,) = [s for s in now["seasons"] if s["number"] == 1]
    if season["evicted"]:
        return "evicted"
    if season["part"]:
        return season["part"]["state"]
    if season["status"] == "partly_held":
        return "asked" if season["asked"] else "held"
    return season["status"]


def _said(conn, fake, pages, tv, key: TitleKey, season: int | None) -> dict[str, str | None]:
    """The word of each place for the title; None where a place says nothing of it."""
    strip.shared.clear()
    ref = f"tmdb-{key.kind}-{key.tmdb_id}"
    page = pages("amy").get(f"/api/watch/title/{ref}").json()
    tv_title = tv.get(f"app/title/{ref}").json()
    nows = {
        "now": pages("alex").get(f"/api/watch/title/{ref}/now").json(),
        "a viewer's now": pages("amy").get(f"/api/watch/title/{ref}/now").json(),
        "the TV's now": tv.get(f"app/title/{ref}/now").json(),
    }
    rows = pages("alex").get("/api/downloads").json()["items"]
    asked = pages("amy").get("/api/watch/asked").json()["items"]
    view = catalog.download_view()
    said: dict[str, str | None] = {
        "title page": _of_now(page["now"], key.kind),
        "TV": _of_now(tv_title["now"], key.kind),
        "status page": engine_status(conn, fake, key, season)["state"],
        "asked row": (asked[0]["download_state"] or asked[0]["state"]) if asked else None,
        **{place: _of_now(now, key.kind) for place, now in nows.items()},
    }
    now = page["now"]
    if not (now["evicted"] or any(season["evicted"] for season in now["seasons"])):
        # An evicted title's card goes by its step, not by the queue.
        said["card"] = view.state(key.kind, key.tmdb_id)[0]
    if status := said["status page"]:
        said["status page"] = {"almost_ready": "waiting_for_space"}.get(status, status)
    for row in rows:
        if row["key"] == f"{key.kind}-{key.tmdb_id}":
            said["Downloads"] = "arriving" if row.get("arriving") else row["state"]
            # How far it is and how long it takes are one number everywhere too.
            for now in nows.values():
                if item := now["item"]:
                    assert (item["percent"], item["minutes"]) == (row["percent"], row["minutes"])
    return {place: MEANS[word] for place, word in said.items()}


@pytest.mark.parametrize(
    ("of", "state"),
    [("film", s) for s in EVERY]
    + [(of, s) for of in ("season", "show") for s in EVERY | PARTLY | TOGETHER],
)
def test_no_two_places_disagree_on_a_title(conn, fake, pages, tv, of, state):
    go, word = (EVERY | PARTLY | TOGETHER)[state]
    key = FILM if of == "film" else SHOW
    season = 1 if of == "season" else None
    insert_download_notification(
        conn, title=NAMES[key], tmdb_id=key.tmdb_id, username="amy", email="a@example.com",
        created_at=now_utc() - timedelta(minutes=1), notified=1, season_number=season,
        media_type=key.kind, service="radarr" if of == "film" else "sonarr",
    )  # fmt: skip

    go(World(conn, fake, key))
    conn.commit()

    said = _said(conn, fake, pages, tv, key, season)
    assert {p: w for p, w in said.items() if w not in (word, None)} == {}
    # Where something is on its way or stuck, Downloads lists it.
    assert "Downloads" in said or word in ("off", "here")


def test_only_an_admin_is_asked_of_a_release_found_and_a_viewer_reads_that_it_is_looked_for(
    conn, fake, pages
):
    fake.add_title(FILM)
    fake.find_in_doubt(FILM, "one", "its name could also mean another")
    conn.commit()
    now = "/api/watch/title/tmdb-movie-501/now"
    states = [pages(who).get(now).json()["item"]["state"] for who in ("alex", "amy")]
    assert states == ["needs_attention", "searching"]
    says = catalog.download_view().says("movie", FILM.tmdb_id)
    told = [card_words.as_told(says, admin=admin) for admin in (True, False)]
    # Nothing looks for it here, as no indexer is set up.
    assert told == ["Needs you", "Not looking yet"]
    assert engine_status(conn, fake, FILM, None)["state"] == "searching"


def _failed_search(w: World) -> None:
    w.fake.searched(w.key, 1 if w.key.kind == "tv" else None)


@pytest.mark.parametrize("key", [FILM, SHOW], ids=["film", "show"])
@pytest.mark.parametrize("state", [*STATES, "not-found"])
def test_a_card_says_the_words_of_its_title_s_page(conn, fake, pages, state, key):
    go = _failed_search if state == "not-found" else STATES[state][0]
    go(World(conn, fake, key))
    conn.commit()
    harness = Path(__file__).parent / "js" / "title_words_harness.js"
    calls = []
    for name in ("alex", "amy"):
        d = pages(name).get(f"/api/watch/title/tmdb-{key.kind}-{key.tmdb_id}").json()
        calls.append(["stand", d, d["now"], name == "alex"])
    ran = run_node(harness, json.dumps(calls))
    assert ran.returncode == 0, ran.stderr
    buttons = [b for b in json.loads(ran.stdout) if b["mode"] in ("way", "stuck")]

    says = catalog.download_view().says(key.kind, key.tmdb_id)

    assert (says is None) == (state == "given-up")
    # The page adds how far a download is.
    told = [re.sub(r"^\d+% · (?!On hold).*", "Downloading", b["text"]) for b in buttons]
    if says is not None:
        assert told == [card_words.as_told(says, admin=admin) for admin in (True, False)]
        on_tv = [tv_app._says(n)((f"tmdb-{key.kind}-{key.tmdb_id}",)) for n in ("alex", "amy")]
        assert on_tv == told


@pytest.mark.parametrize("key", [FILM, SHOW], ids=["film", "show"])
@pytest.mark.parametrize("go", [_searching, _asked_again], ids=["asked", "asked-again"])
@pytest.mark.parametrize(
    ("searches", "outcome", "said"),
    [(0, "", "Not looked for yet"), (1, "", "Not found yet"), (1, "grabbed", "Last copy failed")],
    ids=["never-searched", "found-nothing", "copy-failed"],
)
def test_a_card_of_a_search_that_only_waits_says_what_its_title_s_page_says(
    conn, fake, pages, monkeypatch, searches, outcome, said, go, key
):
    # Until setup is finished every page says that nothing is looked for yet.
    for module in (card_words, title_now):
        monkeypatch.setattr(module, "setup_note", lambda *_a, **_k: None)
    go(World(conn, fake, key))
    fake.searched(key, 1 if key.kind == "tv" else None, times=searches, outcome=outcome)
    conn.commit()
    d = pages("amy").get(f"/api/watch/title/tmdb-{key.kind}-{key.tmdb_id}").json()
    harness = Path(__file__).parent / "js" / "title_words_harness.js"
    ran = run_node(harness, json.dumps([["stand", d, d["now"], False]]))
    assert ran.returncode == 0, ran.stderr
    button = json.loads(ran.stdout)[0]["text"]

    says = catalog.download_view().says(key.kind, key.tmdb_id)

    assert says is not None and says["text"] == button
    assert button == said
    for card in pages("amy").get("/api/watch/library/library/row?type=evicted").json()["items"]:
        assert card["download_state"] == "queued"


@pytest.mark.parametrize("press", ["stop", "resume", "look", "switch-off", "switch-on"])
def test_a_press_is_told_by_the_page_and_the_list_at_once(conn, fake, pages, monkeypatch, press):
    # One build is held for everybody, and only a press ends it here.
    monkeypatch.setattr(titles, "HOLD_S", 3600.0)
    world = World(conn, fake, FILM)
    if press == "resume":
        _paused(world)
    elif press == "switch-on":
        fake.set_wanted(FILM, False)
    elif press != "look":
        _downloading(world)
    conn.commit()
    alex = pages("alex")

    def told() -> tuple[dict | None, dict | None]:
        listed = [i for i in alex.get("/api/downloads").json()["items"] if i["key"] == "movie-501"]
        item = alex.get("/api/watch/title/tmdb-movie-501/now").json()["item"]
        # A search adds to the page's alone when it was last looked for.
        return listed[0] if listed else None, item

    before, build = told(), titles.built_generation()
    manage = "/api/watch/manage/tmdb-movie-501"
    url, body = {
        "stop": ("/api/downloads/movie-501/stop", {}),
        "resume": ("/api/downloads/movie-501/resume", {}),
        "look": (f"{manage}/search", {}),
        "switch-off": (f"{manage}/wanted", {"wanted": False}),
        "switch-on": (f"{manage}/wanted", {"wanted": True}),
    }[press]
    assert alex.post(url, json=body).status_code == 200

    listed, item = told()
    assert titles.built_generation() != build
    # The stand-in starts no search of its own.
    assert (listed, item) != before or press == "look"
    if press in ("stop", "switch-off"):
        assert (listed, item) == (None, None)
    else:
        assert {k: item[k] for k in listed} == listed


def test_a_paused_download_is_told_as_paused_before_one_that_only_waits(conn, fake):
    _each(_queued, _paused)(World(conn, fake, SHOW))

    assert engine_status(conn, fake, SHOW, None)["state"] == "paused"


def test_a_kept_download_is_an_admins_alone_with_one_way_to_remove_it(conn, fake, pages):
    world = World(conn, fake, FILM)
    _then(_kept, _in_library)(world)

    admins = pages("alex").get("/api/downloads").json()["items"]
    viewers = pages("amy").get("/api/downloads").json()["items"]

    assert [r["can"] for r in admins if r["state"] == "kept"] == [["remove"]]
    assert [r for r in viewers if r["state"] == "kept"] == []


def test_a_card_of_a_title_that_waits_for_a_yes_is_on_hold_as_its_page_is(
    conn, fake, pages, monkeypatch
):
    monkeypatch.setattr(card_words, "setup_note", lambda *_a, **_k: None)
    monkeypatch.setattr(title_now, "setup_note", lambda *_a, **_k: None)
    _searching(World(conn, fake, FILM))
    fake.searched(FILM, times=3, outcome="none_taken")
    queue = fake.queue
    asks = Asks("films", "settings/files/library-7")
    monkeypatch.setattr(fake, "queue", lambda: tuple(replace(q, asks=asks) for q in queue()))
    conn.commit()
    d = pages("amy").get(f"/api/watch/title/tmdb-movie-{FILM.tmdb_id}").json()
    harness = Path(__file__).parent / "js" / "title_words_harness.js"
    ran = run_node(harness, json.dumps([["stand", d, d["now"], False]]))
    assert ran.returncode == 0, ran.stderr

    says = catalog.download_view().says(FILM.kind, FILM.tmdb_id)

    assert says is not None
    assert (says["text"], json.loads(ran.stdout)[0]["text"]) == ("On hold", "On hold")


@pytest.mark.parametrize("how", ["searched for", "held"])
def test_an_emailed_link_says_of_a_folder_that_waits_what_a_viewer_is_told_elsewhere(
    conn, fake, monkeypatch, how
):
    world = World(conn, fake, FILM)
    if how == "held":
        fake.hold(world.grab(), "the root folder /media/films is not mounted")
    else:
        fake.searched(FILM, times=3, outcome="library_away")
    queue = fake.queue
    asks = Asks("films", "settings/files/library-7")
    monkeypatch.setattr(fake, "queue", lambda: tuple(replace(q, asks=asks) for q in queue()))
    conn.commit()

    linked = engine_status(conn, fake, FILM, None)

    assert linked["asks"] == {"folder": "films", "page": "", "unwritable": False}
    if how == "held":
        assert linked["stuck"] == "disk"  # what the page words the folder by


def _chosen(w: World) -> str:
    """Another copy a person picked, which there is no room for."""
    w.fake.make_room(5_000)
    release = w.release()
    w.fake.offer(release)
    return w.fake.grab(release, replace_existing=True, picked=True, waits=True)


def _noticed(w: World, kind: str) -> None:
    w.conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, for_title, for_key, need_bytes,"
        " next_bytes, updated_at) VALUES ('/library', ?, ?, ?, 1000, 1000, '2026-01-01')",
        (kind, NAMES[w.key], f"{w.key.kind}:{w.key.tmdb_id}"),
    )


def _going(w: World) -> None:
    _chosen(w)
    _noticed(w, "making_room")


def _tomorrow(w: World) -> None:
    _chosen(w)
    _noticed(w, "limit")


def _found(w: World, **more) -> None:
    """A search of a file marked for replacement, as the queue lists it."""
    episodes = (EpisodeRef(1, 2),) if w.key.kind == "tv" else ()
    search = QueueItem(
        "search-marked", w.key, NAMES[w.key], QueueStatus.SEARCHING, size_bytes=8_000,
        searches=1, episodes=episodes, **more,
    )  # fmt: skip
    queue = w.fake.queue
    w.fake.queue = lambda: (*queue(), search)


def _marked(w: World) -> None:
    """A file marked for replacement, the copy found for which there is no room for."""
    _found(w, attention=NO_ROOM, outcome="no_space")


def _release_in_doubt(w: World) -> None:
    """The same, of a release that may be another title's: an admin is asked first."""
    kept = KeptCopy("wish-1", "A.Release", 1, 8_000, "only the download site says so", found=True)
    _found(w, outcome="unsure_no_space", kept=kept)


def _release_said_to_be_it(w: World) -> None:
    """An admin said yes to it: it is wished for, so titles can be removed for it."""
    _marked(w)
    w.fake.wishes = lambda: ((SimpleNamespace(key=w.key), ()),)


def _pressed(w: World) -> None:
    """Make room, pressed and under way."""
    _chosen(w)
    old = Ordered("old", "An Old Film", 1_000, "", "")
    order = Order(
        "/library", f"{w.key.kind}:{w.key.tmdb_id}", NAMES[w.key], (), "plan", "alex",
        now_utc(), (old,), start=1_000, need=1_000,
    )  # fmt: skip
    save_orders(w.conn, [order])


def _copy_in_doubt(w: World) -> str:
    """Another copy, downloaded and kept as it may be another title's."""
    release = w.release()
    w.fake.offer(release)
    ref = w.fake.grab(release, replace_existing=True)
    w.fake.fail_in_doubt(ref, "a.mkv", "only the download site says so")
    return ref


def _copy_in_doubt_beside_a_pick(w: World) -> None:
    """The same while a copy an admin picked waits for room."""
    _copy_in_doubt(w)
    _chosen(w)


def _used(w: World) -> str:
    """An admin said to use it: it is being put in its place."""
    ref = _copy_in_doubt(w)
    (kept,) = w.fake.kept_downloads()
    w.fake.use_kept(ref, replace=kept.kept.replaces)
    return ref


def _used_no_room(w: World) -> None:
    w.fake.hold(_used(w), NO_ROOM)


def _used_watched(w: World) -> None:
    ref = _used(w)
    queue = w.fake.queue
    w.fake.queue = lambda: tuple(replace(q, waits=True) if q.ref == ref else q for q in queue())


SPACE, ROOM, NEEDS = "Waiting for space", "Making room", "Needs you"
LATE, NEARLY, LOOKED = "Delayed", "Nearly there", "Looked for"
#: What happens to another copy of a file that plays: what the admin's Downloads says of it and
#: a viewer's, then what the title's page says to each, which their cards and TV say too.
COPIES = {
    "titles-are-going": (_going, ROOM, ROOM, ROOM, ROOM),
    "make-room-is-pressed": (_pressed, ROOM, ROOM, ROOM, ROOM),
    "waits-for-tomorrow": (_tomorrow, SPACE, SPACE, SPACE, SPACE),
    "make-room-is-offered": (_chosen, NEEDS, SPACE, SPACE, SPACE),
    "marked-file": (_marked, SPACE, SPACE, SPACE, SPACE),
    "release-said-to-be-it": (_release_said_to_be_it, NEEDS, SPACE, SPACE, SPACE),
    "release-in-doubt-asks": (_release_in_doubt, NEEDS, LOOKED, NEEDS, LOOKED),
    "copy-in-doubt-asks": (_copy_in_doubt, NEEDS, LATE, NEEDS, LATE),
    "copy-in-doubt-beside-a-pick": (_copy_in_doubt_beside_a_pick, NEEDS, SPACE, NEEDS, SPACE),
    "used-copy-waits-for-room": (_used_no_room, NEEDS, SPACE, SPACE, SPACE),
    "used-copy-waits-for-a-viewer": (_used_watched, NEARLY, NEARLY, NEARLY, NEARLY),
    "used-copy-goes-in": (_used, NEARLY, NEARLY, NEARLY, NEARLY),
}
#: Those a person asked for, by the language of its audio.
BY_LANGUAGE = (
    "titles-are-going",
    "make-room-is-pressed",
    "waits-for-tomorrow",
    "make-room-is-offered",
)


def _in_words(text: str) -> str:
    """The state *text* tells of."""
    for word, state in (
        ("Needs you", NEEDS), ("Is this ", NEEDS), ("Delayed", LATE),
        ("An admin has to look", LATE), ("stuck", "stuck"), ("Making room", ROOM),
        ("waits for space", SPACE), ("Waiting for space", SPACE), ("Nearly there", NEARLY),
        ("being put in its place", NEARLY), ("looked for", LOOKED), ("Looking for", LOOKED),
        ("Not found yet", LOOKED), ("Not looking yet", LOOKED),  # no setup here
        ("waits its turn", LOOKED), ("No other copy", LOOKED),
        ("so nothing is removed", LOOKED),
    ):  # fmt: skip
        if word in text:
            return state
    return text


@pytest.mark.parametrize("key", [FILM, SHOW], ids=["film", "season"])
@pytest.mark.parametrize("state", COPIES)
def test_every_place_says_the_same_of_another_copy(conn, fake, pages, tv, key, state):
    go, admins, viewers, admins_page, viewers_page = COPIES[state]
    world = World(conn, fake, key)
    fake.finish(world.grab())
    season = 1 if key.kind == "tv" else None
    insert_media_item(
        conn, id="88", title=NAMES[key], media_type="season" if season else "movie",
        season_number=season, plex_rating_key="88",
        show_rating_key="87" if season else None, show_title=NAMES[key] if season else None,
    )  # fmt: skip
    conn.execute("UPDATE media_items SET tmdb_id = ?", (key.tmdb_id,))
    if season:  # Plex lists its episodes, so they play
        keys = json.dumps([{"number": n, "key": str(900 + n)} for n in (1, 2, 3)])
        conn.execute("UPDATE media_items SET episode_keys = ?", (keys,))
    insert_download_notification(
        conn, title=NAMES[key], tmdb_id=key.tmdb_id, username="amy", email="a@example.com",
        created_at=now_utc() - timedelta(minutes=1), notified=1,
        media_type=key.kind, service="sonarr" if season else "radarr",
    )  # fmt: skip
    go(world)
    conn.commit()
    ref = f"tmdb-{key.kind}-{key.tmdb_id}"
    harness = Path(__file__).parent / "js" / "title_words_harness.js"

    for name, admin, word, pages_say in (
        ("alex", True, admins, admins_page), ("amy", False, viewers, viewers_page),
    ):  # fmt: skip
        (row,) = [
            r
            for r in pages(name).get("/api/downloads").json()["items"]
            if r["key"] == f"{key.kind}-{key.tmdb_id}"
        ]
        d = pages(name).get(f"/api/watch/title/{ref}").json()
        d.update(play={"href": "/play"}, in_library=True)
        nows = [pages(name).get(f"/api/watch/title/{ref}/now").json()]
        if name == "amy":
            nows.append(tv.get(f"app/title/{ref}/now").json())
        calls = [["holds", row], ["say", row, None]]
        for now in nows:
            calls.append(["line", d, now, admin])
            if season:
                calls.append(["season", now["seasons"][0], admin, now, {}])
        ran = run_node(harness, json.dumps(calls))
        assert ran.returncode == 0, ran.stderr
        holds, listed, *told = json.loads(ran.stdout)

        view = catalog.download_view()
        cards = {
            "card": card_words.as_told(view.says(key.kind, key.tmdb_id), admin=admin),
            "TV card": tv_app._says(name)((ref,)),
        }
        assert _in_words(NEEDS if holds else listed["when"]) == word, "Downloads"
        assert {c: _in_words(text) for c, text in cards.items()} == dict.fromkeys(cards, pages_say)
        if word in (SPACE, ROOM):  # it is called what the title's page calls it
            assert row["copy"] == "another"
        # A season's row may leave a question to the line above it.
        # Of a release found, a viewer's page of a film that plays says nothing.
        texts = [a["text"] for a in told if a and a["text"] != "3 episodes"]
        assert texts or (state == "release-in-doubt-asks" and not admin), told
        assert [_in_words(text) for text in texts] == [pages_say] * len(texts), texts

    linked = engine_status(conn, fake, key, season)  # the page of an emailed link: a viewer's
    said = linked.get("state_label", "")
    if not linked.get("space"):
        shown = {"kind": "film", "state": linked["state"], "stuck": linked.get("stuck"), "can": []}
        ran = run_node(harness, json.dumps([["pill", shown, None]]))
        said = json.loads(ran.stdout)[0]["text"]
    assert _in_words(said) == viewers, linked

    copy = SimpleNamespace(
        arr_id=fake.ids_of(key).title, scope="movie" if season is None else "season",
        season_number=season, episode_id=None, asked_at=now_utc().isoformat(),
    )  # fmt: skip
    item = SimpleNamespace(
        type="movie" if season is None else "episode", rating_key="88" if season is None else "89",
        parent_rating_key=None if season is None else "88", parent_index=season, index=2,
    )  # fmt: skip
    read = languages_api._engine_reader(conn, fake, item, [copy])(copy)
    if state in BY_LANGUAGE:
        row_says = {"making_room": ROOM, "waiting_for_space": SPACE}
        assert read is not None and row_says.get(read[0], read[0]) == pages_say
