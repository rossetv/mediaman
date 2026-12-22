"""What each page says of one title as it goes through its states: its card, its title page, the
asked row, Downloads, the TV and the emailed link's status never tell two different things."""

# ruff: noqa: F811 - the fixtures shared from the TV's and Watch's tests are taken as arguments

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import strip
from mediaman.domain.engine import current
from mediaman.domain.engine.api import NO_ROOM, EpisodeRef, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library import catalog
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.download.status._engine import engine_status
from mediaman.web.routes.downloads import router as downloads_router
from mediaman.web.routes.downloads_act import router as act_router
from mediaman.web.routes.watch import asked_api, catalog_api
from tests.helpers.factories import insert_admin_user, insert_download_notification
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
    "paused": (_paused, "waits"),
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
#: Downloads lists each of the two by itself, so only the other places speak for the title.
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
        catalog_api.router, asked_api.router, downloads_router, act_router, conn=conn
    )  # fmt: skip

    def client(name: str) -> TestClient:
        made = TestClient(web)
        made.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return made

    return client


def _of_title(body: dict, kind: str) -> str | None:
    """What a title page's data says of the film, or of the show's one season."""
    if kind == "movie":
        evicted = body.get("evicted")
        return evicted["step"] if evicted else (body.get("download") or {}).get("state")
    for gone in body.get("evicted_seasons") or []:
        return gone["step"]
    (season,) = [s for s in [*body["seasons"], *body["more_seasons"]] if s["number"] == 1]
    if season["status"] == "partly_held":
        return "asked" if season["asked"] else "held"
    return season["status"]


def _said(conn, fake, pages, tv, key: TitleKey, season: int | None) -> dict[str, str | None]:
    """The word of each place for the title; None where a place says nothing of it."""
    strip.shared.clear()
    strip.on_page.clear()
    ref = f"tmdb-{key.kind}-{key.tmdb_id}"
    page = pages("amy").get(f"/api/watch/title/{ref}").json()
    tv_title = tv.get(f"app/title/{ref}").json()
    downloads = pages("alex").get("/api/downloads").json()
    rows = [i for i in [downloads["hero"], *downloads["queue"]] if i]
    asked = pages("amy").get("/api/watch/asked").json()["items"]
    view = catalog.download_view()
    said: dict[str, str | None] = {
        "title page": _of_title(page, key.kind),
        "TV": _of_title(tv_title, key.kind),
        "status page": engine_status(conn, fake, key, season)["state"],
        "asked row": (asked[0]["download_state"] or asked[0]["state"]) if asked else None,
    }
    if not (page.get("evicted") or page.get("evicted_seasons")):
        # An evicted title's card goes by its step, which is the title page's.
        said["card"] = view.state(key.kind, key.tmdb_id)[0]
    if status := said["status page"]:
        said["status page"] = {"almost_ready": "waiting_for_space"}.get(status, status)
    for row in rows:
        said["Downloads"] = "waiting_for_space" if row.get("space") else row["state"]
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
    if state in TOGETHER:
        assert said.pop("Downloads", None)
        said["Downloads"] = word
    assert {p: w for p, w in said.items() if w not in (word, None)} == {}
    # Where something is on its way or stuck, Downloads lists it; else it lists nothing.
    assert ("Downloads" in said) is (word not in ("off", "here"))


def test_a_paused_download_is_told_as_paused_before_one_that_only_waits(conn, fake):
    _each(_queued, _paused)(World(conn, fake, SHOW))

    assert engine_status(conn, fake, SHOW, None)["state"] == "paused"


def test_a_kept_download_is_an_admins_alone_with_one_way_to_remove_it(conn, fake, pages):
    world = World(conn, fake, FILM)
    _then(_kept, _in_library)(world)
    admin, viewer = pages("alex"), pages("amy")
    files = fake.files_of(FILM)

    body = admin.get("/api/downloads").json()

    (kept,) = body["kept"]
    assert (body["hero"], body["queue"]) == (None, []) and "couldn’t place" in kept["attention"]
    # The film that came after it is there to play.
    assert [r["title"] for r in body["recent"]] == [NAMES[FILM]]
    assert "kept" not in viewer.get("/api/downloads").json()
    url = f"/api/downloads/{kept['id']}"
    assert admin.post(f"{url}/try-again", json={}).status_code == 404
    assert viewer.post(f"{url}/remove", json={}).status_code == 403

    assert admin.post(f"{url}/remove", json={}).status_code == 200

    assert "kept" not in admin.get("/api/downloads").json()
    assert fake.queue() == () and fake.files_of(FILM) == files
    assert admin.post(f"{url}/remove", json={}).status_code == 404


def test_more_titles_on_the_asked_row_ask_the_engine_no_more_often(conn, fake, pages, monkeypatch):
    calls: Counter[str] = Counter()
    for name in ("queue", "states", "kept_downloads"):
        real = getattr(fake, name)
        monkeypatch.setattr(
            fake, name, lambda *a, _n=name, _r=real: (calls.update([_n]), _r(*a))[1]
        )
    for n in range(5):
        key = TitleKey("movie", 700 + n)
        fake.know_movie(key.tmdb_id, f"Lantern {n}", year=2024)
        fake.add_title(key)
        insert_download_notification(
            conn, title=f"Lantern {n}", tmdb_id=key.tmdb_id, username="amy", notified=1,
            email="a@example.com", created_at=now_utc(),
        )  # fmt: skip
    conn.commit()

    items = pages("amy").get("/api/watch/asked").json()["items"]

    assert len(items) == 5
    assert calls == {"queue": 1, "states": 1}
