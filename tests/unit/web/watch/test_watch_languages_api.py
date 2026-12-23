"""Tests for another language of a title: subtitles Plex adds, and another copy with the audio,
which the download engine finds and downloads."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import defusedxml.ElementTree as ET
import pytest

from mediaman.domain.downloads import space, titles
from mediaman.domain.engine import current, news_server
from mediaman.domain.engine.api import (
    Asks,
    ChoiceWaits,
    DailyLimitUsed,
    EngineError,
    EngineUnavailable,
    EpisodeRef,
    Evicted,
    GrabRefused,
    NamesNoEpisode,
    PickNotServed,
    Rejection,
    RejectionKind,
    ReleaseGone,
)
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.grab.grabber import LibraryAsks, LibraryAway, LibraryWaking
from mediaman.domain.engine.library import store
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.domain.library.metadata.plex_watch import (
    PlexItem,
    PlexItemNotFound,
    PlexMedia,
    PlexUnavailable,
    PlexWatch,
    SubtitleFound,
)
from mediaman.domain.media_actions import requests as download
from mediaman.domain.media_actions import swap
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.repository import language_copies
from mediaman.web.routes.watch import languages_api, tracks_api
from tests.unit.domain.media_actions.test_swap import (
    NOW,
    SHOW,
    _Boom,
    coming,
    release,
    show_engine,
    switch_on,
)

PLEX_URL = "http://plex-lan.example.test:32400"

# Episode 7 of season 1 (key 210) of a show, in Japanese and German, and a film in a library that
# is not scanned.
AUDIO = '<Stream id="11" streamType="2" languageCode="jpn" selected="1"/><Stream id="12" streamType="2" languageCode="ger"/>'
# Episodes with English audio besides.
ENGLISH: dict[str, str] = {}
# Episodes 7 and 8 of season 1, by the file each has in Plex.
PART = {"201": "501", "202": "502"}


def _item(key: str) -> PlexItem:
    if key in PART:
        media = PlexMedia(part_id=PART[key], part_size="1300000000", resolution="1080")
        return PlexItem("episode", key, "Ep", "", None, 1500, "1", None, False,
                        index=int(key) - 194, parent_index=1, parent_rating_key="210",
                        grandparent_rating_key="199", grandparent_title="Show", media=media)  # fmt: skip
    if key == "301":
        return PlexItem("movie", key, "Elsewhere", "", 2020, 6000, "9", None, False)
    raise PlexItemNotFound("Item not found in Plex")


class FakeManager:
    def __init__(self) -> None:
        self.added: list[tuple[str, str]] = []

    def add_subtitle(self, rating_key, key):
        self.added.append((rating_key, key))
        return "40"


def _offering_audio() -> FakeEngine:
    """The engine tracking the show, offering episodes 7 and 8 of season 1 with other audio."""
    fake = show_engine()
    for name, number, languages in (
        ("Show.S01E07.JAPANESE.1080p", 7, ("ja",)),
        ("Show.S01E07.MULTi.ENG.1080p", 7, ("multi", "en", "ja")),
        ("Show.S01E07.ENG.720p", 7, ("en",)),
        ("Show.S01E08.ENG.1080p", 8, ("en",)),
    ):
        fake.offer(
            release(
                SHOW, name, quality="Bluray-1080p", episodes=(EpisodeRef(1, number),),
                languages=languages,
            )
        )  # fmt: skip
    # Its clock, which dates its events, a little ahead of the one the copies are noted by.
    fake.advance(datetime.now(UTC) - NOW + timedelta(seconds=30))
    return fake


@pytest.fixture
def engine():
    return _offering_audio()


@pytest.fixture
def manager():
    return FakeManager()


@pytest.fixture
def app(app_factory, conn, monkeypatch, engine, manager):
    for key, value in (("plex_url", PLEX_URL), ("plex_token", "tok"), ("plex_libraries", '["1"]')):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES (?, ?, 0, datetime('now'))",
            (key, value),
        )
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, season_number, plex_library_id,"
        " plex_rating_key, tmdb_id, added_at, file_path, file_size_bytes)"
        " VALUES ('210', 'Show', 'anime_season', 1, 1, '210', 700, datetime('now'), '/m', 1)"
    )
    conn.commit()
    switch_on(monkeypatch, conn, engine)
    for limiter in ("_LIMITER", "_COPY_SEARCH_LIMITER"):
        monkeypatch.setattr(languages_api, limiter, RateLimiter(60, 60, key="actor"))
    monkeypatch.setattr(tracks_api, "_LIMITER", RateLimiter(60, 60, key="actor"))
    monkeypatch.setattr(download, "DOWNLOAD_ADMIN_LIMITER", RateLimiter(60, 60, key="actor"))
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks=False: _item(key))
    monkeypatch.setattr(
        PlexWatch,
        "_metadata",
        lambda self, key, query="": (
            None,
            ET.fromstring(
                f"<Video><Media><Part>{AUDIO + ENGLISH.get(key, '') if key in PART else ''}</Part></Media></Video>"
            ),
        ),
    )
    monkeypatch.setattr(
        PlexWatch,
        "search_subtitles",
        lambda self, key, language: [
            SubtitleFound(
                f"/sub/{language}/1", "Show.S01E07.srt", "OpenSubtitles", 9.0, False, False
            )
        ],
    )
    monkeypatch.setattr(PlexWatch, "episode_parts", lambda self, season: dict(PART))
    _season_of(monkeypatch, "jpn ger", "jpn ger")
    monkeypatch.setattr(languages_api, "get_stream_manager", lambda: manager)
    return app_factory(languages_api.router, conn=conn)


@pytest.fixture
def searched(engine, monkeypatch):
    """What the engine was asked to search for."""
    asked: list[tuple] = []
    search = engine.search_releases

    def spy(*of):
        asked.append(of)
        return search(*of)

    monkeypatch.setattr(engine, "search_releases", spy)
    return asked


@pytest.fixture
def alice(app, conn, authed_client):
    return authed_client(app, conn, username="alice")


@pytest.fixture
def bob(app, conn, authed_client):
    return authed_client(app, conn, username="bob")


def _search(client, language="en", scope="episode"):
    return client.get(f"/api/watch/languages/201/audio?language={language}&scope={scope}")


def _ask(client, scope="episode", key="201"):
    body = {"language": "en", "scope": scope, "index": 0}
    return client.post(f"/api/watch/languages/{key}/audio", json=body)


def _ask_episode(client):
    _search(client)
    return _ask(client)


def _copies(client, key="201"):
    resp = client.get(f"/api/watch/languages/{key}")
    assert resp.status_code == 200, resp.text
    return resp.json()["copies"]


def _going(engine) -> str:
    """The download a copy asked for has started."""
    return next(q.ref for q in engine.queue() if q.replaces_existing and q.release_name)


def test_copies_offered_have_the_language_and_would_be_taken_best_first(alice, searched):
    resp = _search(alice)

    assert resp.status_code == 200, resp.text
    found = resp.json()["found"]
    # Japanese alone lacks it; the rest come in the engine's own order.
    assert [c["languages"] for c in found] == [["en", "ja"], ["en"]]
    assert [c["loses"] for c in found] == [["de"], ["ja", "de"]]
    assert searched == [(SHOW, 1, 7)]


def test_a_copy_there_is_no_room_for_is_offered_and_waits_for_room(alice, engine):
    engine.make_room(3_999)
    assert [c["waits"] for c in _search(alice).json()["found"]] == [True, True]

    assert _ask(alice).status_code == 200
    ref = _going(engine)
    (copy,) = _copies(alice)
    assert copy["status"] == "waiting_for_space"

    engine.make_room(None)
    (copy,) = _copies(alice)
    assert copy["status"] == "downloading" and _going(engine) == ref

    engine.cancel(ref)
    (copy,) = _copies(alice)
    assert copy["status"] == "failed", "called back, another can be asked for"


def test_a_copy_only_a_person_takes_is_offered_last_with_why_and_can_be_asked_for(alice, engine):
    why = "the downloads by ELSE so far were, or may be, of Another Show (2010)"
    engine.offer(
        release(
            SHOW, "Show.S01E07.ENG.2160p", quality="Bluray-2160p", languages=("en",),
            episodes=(EpisodeRef(1, 7),), rejections=(Rejection(RejectionKind.GROUP, why),),
        )
    )  # fmt: skip
    found = _search(alice).json()["found"]
    assert [(c["quality"], c["why"]) for c in found] == [
        ("Bluray-1080p", None), ("Bluray-1080p", None), ("Bluray-2160p", why),
    ]  # fmt: skip
    # It waits for nothing but a person.
    assert found[-1]["waits"] is False

    body = {"language": "en", "scope": "episode", "index": 2}
    assert alice.post("/api/watch/languages/201/audio", json=body).status_code == 200
    assert "2160p" in next(q.release_name for q in engine.queue() if q.ref == _going(engine))


@pytest.mark.parametrize("mode", ["on", "off"])
def test_an_offer_says_titles_may_go_only_where_eviction_is_on(
    alice, engine, conn, monkeypatch, mode
):
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('eviction_mode', ?, 0, datetime('now'))",
        (mode,),
    )
    conn.commit()
    folder = engine.title_for("tv", tmdb_id=SHOW.tmdb_id).folder.rpartition("/")[0]
    disk = LibraryDisk("disk", ("1",), (folder,), 100 << 30, 1 << 30, True)
    monkeypatch.setattr(space, "library_disks", lambda conn: [disk])
    engine.make_room(3_999)

    found = _search(alice).json()["found"]

    assert [(c["waits"], c["evicts"]) for c in found] == [(True, mode == "on")] * 2


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_only_an_admin_is_told_the_indexer_of_a_copy(alice, conn, role):
    conn.execute("UPDATE admin_users SET role = ?", (role,))
    conn.commit()

    named = [c["indexer"] for c in _search(alice).json()["found"]]

    assert [name is not None for name in named] == [role == "admin"] * 2


def test_a_search_the_daily_limits_stopped_says_so(alice, engine, monkeypatch):
    def used_up(*of):
        raise DailyLimitUsed

    monkeypatch.setattr(engine, "search_releases", used_up)

    resp = _search(alice)

    assert resp.status_code == 502, resp.text
    assert "daily limit" in resp.json()["message"]


def test_a_whole_season_is_searched_by_its_number(alice, searched):
    assert _search(alice, scope="season").status_code == 200
    assert searched == [(SHOW, 1)]


def test_a_copy_is_grabbed_as_a_replacement_only_from_that_person_s_own_search(
    alice, bob, engine, conn
):
    _search(alice)

    refused = _ask(bob)
    assert refused.status_code == 409
    assert coming(engine) == []

    resp = _ask(alice)
    assert resp.status_code == 200, resp.text
    (grab,) = [q for q in engine.queue() if q.release_name]
    assert grab.release_name == "Show.S01E07.MULTi.ENG.1080p" and grab.replaces_existing
    row = conn.execute("SELECT arr_id, episode_id FROM language_copies").fetchone()
    ids = engine.ids_of(SHOW)
    assert (row["arr_id"], row["episode_id"]) == (ids.title, ids.episodes[EpisodeRef(1, 7)])


def test_no_search_or_copy_is_had_for_a_title_the_person_cannot_watch(
    alice, engine, searched, manager
):
    assert alice.get("/api/watch/languages/301/audio?language=en&scope=movie").status_code == 404
    assert _ask(alice, "movie", "301").status_code == 404
    sub = {"language": "en", "index": 0}
    assert alice.post("/api/watch/languages/301/subtitles", json=sub).status_code == 404
    assert searched == coming(engine) == manager.added == []


def test_a_copy_asked_for_shows_its_progress_then_says_when_it_came_without_the_language(
    alice, bob, engine
):
    _ask_episode(alice)
    engine.progress(_going(engine), 1_000)

    # Anyone watching the episode sees it on its way.
    copies = _copies(bob)
    assert [(c["language"], c["status"], c["progress"]) for c in copies] == [
        ("en", "downloading", 75)
    ]

    # In Plex as a new file, still Japanese and German only.
    engine.finish(_going(engine))
    PART["201"] = "601"
    try:
        copies = _copies(alice)
    finally:
        PART["201"] = "501"
    assert [(c["language"], c["status"]) for c in copies] == [("en", "lacks")]


def _season_of(monkeypatch, *audio: str, unread: int = 0) -> None:
    """Season 1 with an episode for each of *audio*, the languages in it, and *unread* more."""
    nodes = []
    for n, codes in enumerate(audio):
        streams = "".join(
            f'<Stream id="{i}" streamType="2" languageCode="{c}"/>'
            for i, c in enumerate(codes.split(), 1)
        )
        streams += '<Stream id="8" streamType="3" languageCode="por" codec="srt"/>' * (n == 0)
        streams += '<Stream id="9" streamType="3" languageCode="spa" codec="srt" forced="1"/>'
        nodes.append(
            ET.fromstring(
                f'<Video type="episode" ratingKey="{201 + n}"><Media><Part>{streams}</Part>'
                "</Media></Video>"
            )
        )
    monkeypatch.setattr(PlexWatch, "season_nodes", lambda *_a: (nodes, len(nodes) + unread))


def test_a_season_s_languages_are_those_of_each_of_its_episodes(alice, monkeypatch):
    _season_of(monkeypatch, "jpn fre", "jpn", unread=1)

    answer = alice.get("/api/watch/languages/201?scope=season").json()

    assert answer["episodes"] == [
        {"key": "201", "audio": ["ja", "fr"], "subtitles": ["pt"]},
        {"key": "202", "audio": ["ja"], "subtitles": []},
    ]
    assert answer["unread"] == 1
    assert "episodes" not in alice.get("/api/watch/languages/201").json()


def test_a_copy_of_a_season_says_what_any_episode_would_lose_and_how_many(
    alice, monkeypatch, engine
):
    _season_of(monkeypatch, "jpn eng", "jpn fre", "jpn fre", unread=2)
    engine.offer(
        release(
            SHOW, "Show.S01.ENG.JAP.1080p", quality="Bluray-1080p", languages=("en", "ja", "de"),
            episodes=(EpisodeRef(1, 7), EpisodeRef(1, 8)),
        )
    )  # fmt: skip

    answer = _search(alice, scope="season").json()

    [pack] = [f for f in answer["found"] if "de" in f["languages"]]
    assert (pack["loses"], pack["loses_in"]) == (["fr"], {"fr": 2})
    assert (answer["files"], answer["unread"]) == (3, 2)


def test_no_copy_of_a_season_is_offered_while_its_episodes_cannot_be_read(alice, monkeypatch):
    def down(*_a):
        raise PlexUnavailable("Plex could not be reached")

    monkeypatch.setattr(PlexWatch, "season_nodes", down)

    assert _search(alice, scope="season").status_code >= 500


def test_a_search_for_subtitles_says_whether_the_title_has_some(alice, monkeypatch):
    signs = '<Stream id="14" streamType="3" languageCode="{}" codec="srt"{}/>'
    streams = signs.format("eng", "") + signs.format("por", ' forced="1"')
    monkeypatch.setitem(ENGLISH, "201", streams)

    def has(language):
        url = f"/api/watch/languages/201/subtitles?language={language}"
        return alice.get(url).json()["has"]

    assert (has("en"), has("pt")) == (True, False)


def test_subtitles_added_are_only_those_the_person_s_search_found(alice, bob, manager):
    assert alice.get("/api/watch/languages/201/subtitles?language=pt").status_code == 200

    assert (
        bob.post(
            "/api/watch/languages/201/subtitles", json={"language": "pt", "index": 0}
        ).status_code
        == 409
    )
    resp = alice.post("/api/watch/languages/201/subtitles", json={"language": "pt", "index": 0})

    assert resp.json()["subtitle"] == "40"
    assert manager.added == [("201", "/sub/pt/1")]


def test_settled_and_long_asked_copies_are_forgotten(conn, authed_client, app):
    from datetime import UTC, datetime, timedelta

    from mediaman.web.repository import language_copies

    authed_client(app, conn, username="carol")
    now = datetime(2026, 11, 28, 12, tzinfo=UTC)
    rows = [("asked", 1, None), ("asked", 40, None), ("lacks", 20, 15), ("ready", 3, 2)]
    for state, asked_days, done_days in rows:
        conn.execute(
            "INSERT INTO language_copies (username, rating_key, scope, language, service, arr_id,"
            " release_languages, quality, asked_at, state, done_at)"
            " VALUES ('carol', '1', 'movie', 'en', 'radarr', 1, '[]', '', ?, ?, ?)",
            (
                (now - timedelta(days=asked_days)).isoformat(),
                state,
                None if done_days is None else (now - timedelta(days=done_days)).isoformat(),
            ),
        )
    conn.commit()

    assert language_copies.prune(conn, now) == 2

    left = conn.execute("SELECT state FROM language_copies ORDER BY id").fetchall()
    assert [r[0] for r in left] == ["asked", "ready"]


def test_a_season_copy_that_came_without_the_language_says_so_on_each_episode(alice, engine):
    _search(alice, scope="season")
    _ask(alice, "season")
    engine.finish(_going(engine))
    assert [c["status"] for c in _copies(alice, "202")] == ["waiting"]

    PART["202"] = "602"
    try:
        copies = _copies(alice, "202")
    finally:
        PART["202"] = "502"

    assert [(c["scope"], c["status"]) for c in copies] == [("season", "lacks")]


def test_the_same_copy_is_not_downloaded_twice(alice, engine):
    again = _ask_episode(alice)
    assert again.status_code == 200, again.text

    again = _ask_episode(alice)

    assert again.status_code == 409
    assert again.json()["error"] == "already_asked"
    assert coming(engine) == ["Show.S01E07.MULTi.ENG.1080p"]


@pytest.mark.parametrize(("rate", "minutes"), [(2, 25), (0, None)], ids=["a rate", "no rate"])
def test_a_copy_on_its_way_says_how_long_it_has_left(alice, engine, rate, minutes):
    _ask_episode(alice)
    engine.progress(_going(engine), 3_000, bytes_per_second=rate)

    (copy,) = _copies(alice)

    assert copy["minutes_left"] == minutes


@pytest.mark.parametrize(
    ("limiter", "module", "ask"),
    [
        ("_LIMITER", languages_api, lambda c: c.get("/api/watch/languages/201")),
        (
            "_LIMITER",
            languages_api,
            lambda c: c.get("/api/watch/languages/201/subtitles?language=de"),
        ),
        ("_COPY_SEARCH_LIMITER", languages_api, lambda c: _search(c)),
        (
            "DOWNLOAD_ADMIN_LIMITER",
            download,
            lambda c: _ask(c),
        ),
    ],
)
def test_each_way_is_limited_per_person(alice, monkeypatch, limiter, module, ask):
    monkeypatch.setattr(module, limiter, RateLimiter(1, 60, key="actor"))
    ask(alice)
    assert ask(alice).status_code == 429


@pytest.mark.parametrize(
    "path",
    [
        "/api/watch/languages/201/subtitles?language=zz",
        "/api/watch/languages/201/subtitles?language=por",
        "/api/watch/languages/201/audio?language=zz&scope=episode",
        "/api/watch/languages/201/audio?language=en&scope=everything",
    ],
)
def test_an_unknown_language_or_scope_is_refused_before_plex_or_the_engine_is_asked(
    alice, monkeypatch, path
):
    monkeypatch.setattr(current, "_published", [_Boom()])
    asked = []
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks=False: asked.append(key))

    assert alice.get(path).status_code == 422
    assert asked == []


def test_a_film_has_no_episode_or_season_to_search(alice, monkeypatch, searched):
    film = PlexItem("movie", "401", "F", "", 2020, 60, "1", None, False)
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks=False: film)
    assert alice.get("/api/watch/languages/401/audio?language=en&scope=season").status_code == 422
    assert searched == []


def test_a_person_has_at_most_so_many_subtitle_adds_under_way(alice, monkeypatch, manager):
    monkeypatch.setattr(languages_api, "ADDS_AT_ONCE", 1)
    under_way = threading.Event()
    go_on = threading.Event()

    def slow(rating_key, key):
        under_way.set()
        go_on.wait(5)
        return "40"

    monkeypatch.setattr(manager, "add_subtitle", slow)
    add = {"language": "de", "index": 0}
    alice.get("/api/watch/languages/201/subtitles?language=de")
    first = threading.Thread(
        target=alice.post, args=("/api/watch/languages/201/subtitles",), kwargs={"json": add}
    )
    first.start()
    try:
        assert under_way.wait(5)
        assert alice.post("/api/watch/languages/201/subtitles", json=add).status_code == 429
    finally:
        go_on.set()
        first.join(5)
    assert alice.post("/api/watch/languages/201/subtitles", json=add).status_code == 200


def test_only_two_letter_codes_plex_takes_are_searched():
    bad = {"iw", "fil", "por", "pob", "chi"}
    codes = languages_api.SUBTITLE_LANGUAGES
    assert all(len(c) == 2 and c.islower() and c not in bad for c in codes)
    assert {"he", "pt", "en"} <= set(codes)


def test_a_season_copy_is_not_taken_as_in_by_an_episode_that_already_had_the_language(
    alice, engine
):
    _search(alice, scope="season")
    _ask(alice, "season")
    engine.finish(_going(engine))
    # Before Plex has the new files, viewed from an episode whose own file already had English.
    ENGLISH["202"] = '<Stream id="13" streamType="2" languageCode="eng"/>'
    try:
        _copies(alice, "202")
    finally:
        ENGLISH.clear()

    assert [c["status"] for c in _copies(alice)] == ["waiting"]
    _search(alice, scope="season")
    assert _ask(alice, "season").json()["error"] == "already_asked"


def test_a_search_result_is_taken_once(alice, engine, monkeypatch):
    monkeypatch.setattr(languages_api.language_copies, "asked_already", lambda *a: False)
    again = _ask_episode(alice)
    assert again.status_code == 200, again.text

    again = _ask(alice)

    assert again.json()["error"] == "search_again"
    assert len(coming(engine)) == 1


def test_a_copy_put_in_place_under_the_same_file_id_is_in_once_it_has_the_language(alice, engine):
    _ask_episode(alice)
    engine.finish(_going(engine))
    # Replaced at the same path: Plex keeps the file's id, and now has English.
    ENGLISH["201"] = '<Stream id="13" streamType="2" languageCode="eng"/>'
    try:
        copies = _copies(alice)
    finally:
        ENGLISH.clear()

    assert copies == []
    again = _ask_episode(alice)
    assert again.status_code == 200, again.text


@pytest.mark.parametrize(
    ("then", "shown"),
    [
        (lambda engine, ref: engine.hold(ref, "no video in it"), ("stuck", 0)),
        (lambda engine, ref: engine.downloaded(ref), ("importing", 99)),
    ],
    ids=["held", "importing"],
)
def test_a_copy_that_is_being_put_in_place_or_will_not_be_says_so(alice, engine, then, shown):
    _ask_episode(alice)
    then(engine, _going(engine))

    (copy,) = _copies(alice)

    assert (copy["status"], copy["progress"]) == shown


def test_a_copy_that_failed_says_so_and_no_longer_stands_in_the_way_of_another(alice, engine):
    _ask_episode(alice)
    engine.fail(_going(engine), "broken")
    assert [c["status"] for c in _copies(alice)] == ["failed"]
    # Nothing the engine fetched of its own covers the episode any more.
    for other in [q for q in engine.queue() if q.release_name]:
        engine.cancel(other.ref)

    again = _ask_episode(alice)

    assert again.status_code == 200, again.text
    assert len(coming(engine)) == 1


def test_a_copy_another_was_asked_of_reads_as_looked_for_until_the_search_ends(alice, conn, engine):
    _ask_episode(alice)
    # Its download is gone, and the engine's search for the next one has not run yet.
    engine.cancel(_going(engine))
    now = datetime.now(UTC).isoformat()
    series = store.add_series(conn, tmdb_id=SHOW.tmdb_id, title="Show", now=now)
    conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, season_number, reason, priority,"
        " created_at) VALUES ('tv', ?, 1, 'retry', 1, ?)",
        (series, now),
    )
    conn.commit()

    assert [c["status"] for c in _copies(alice)] == ["waiting"]


def test_a_season_copy_with_one_download_failed_is_still_on_its_way_by_the_others(alice, engine):
    _search(alice, scope="season")
    _ask(alice, "season")
    first = _going(engine)
    eight = next(r for r in engine.search_releases(SHOW, 1, 8) if "E08.ENG" in r.name)
    engine.grab(eight, replace_existing=True)

    engine.fail(first, "broken")

    assert [c["status"] for c in _copies(alice)] == ["downloading"]


def test_picking_a_copy_the_indexer_no_longer_has_says_so(alice, engine, monkeypatch):
    def gone(*args, **kwargs):
        raise ReleaseGone("no")

    _search(alice)
    monkeypatch.setattr(engine, "grab", gone)

    said = _ask(alice).json()

    # Not "search_again", which the page words as a search too old.
    assert said["error"] == "gone" and "indexer no longer has" in said["message"]


@pytest.mark.parametrize(
    ("refusal", "status"),
    [(ReleaseGone, 409), (Evicted, 409), (GrabRefused, 409), (EngineError, 502)],
)
def test_a_copy_the_engine_does_not_take_is_not_kept(alice, engine, monkeypatch, refusal, status):
    def refuse(*args, **kwargs):
        raise refusal("no")

    grab = engine.grab
    _search(alice)
    monkeypatch.setattr(engine, "grab", refuse)

    assert _ask(alice).status_code == status
    assert _copies(alice) == []

    monkeypatch.setattr(engine, "grab", grab)
    if refusal in (GrabRefused, EngineError):
        # What the search found is kept, so the same copy can be tried again.
        assert _ask(alice).status_code == 200


def test_a_pick_while_a_chosen_copy_waits_says_that_one_waits(alice, engine, monkeypatch):
    def refuse(*args, **kwargs):
        raise ChoiceWaits("no")

    _search(alice)
    monkeypatch.setattr(engine, "grab", refuse)

    said = _ask(alice)

    assert said.status_code == 409 and "has been chosen" in said.json()["message"]


def test_the_copy_a_person_takes_from_the_list_is_their_own_pick(alice, engine, monkeypatch):
    how: list[dict] = []
    grab = engine.grab
    monkeypatch.setattr(engine, "grab", lambda found, **kw: how.append(kw) or grab(found, **kw))
    _search(alice)
    assert _ask(alice).status_code == 200
    assert how == [{"replace_existing": True, "picked": True, "waits": True}]


@pytest.mark.parametrize(
    ("role", "said"),
    [
        ("admin", "Alpha did not hand over that copy."),
        ("viewer", "The indexer didn’t hand over that copy."),
    ],
)
def test_a_picked_copy_the_indexer_did_not_hand_over_says_why_and_is_kept(
    alice, engine, conn, monkeypatch, role, said
):
    def refuse(*args, **kwargs):
        raise PickNotServed("Alpha did not hand over that copy.")

    conn.execute("UPDATE admin_users SET role = ? WHERE username = 'alice'", (role,))
    conn.commit()

    grab = engine.grab
    _search(alice)
    monkeypatch.setattr(engine, "grab", refuse)

    message = _ask(alice).json()["message"]

    assert message == f"{said} Nothing was asked for."
    monkeypatch.setattr(engine, "grab", grab)
    assert _ask(alice).status_code == 200


@pytest.mark.parametrize(
    ("role", "said"),
    [
        ("admin", "NZBGet gets nothing from its news server"),
        ("viewer", "An admin has to look at the downloads first"),
    ],
)
def test_a_copy_asked_while_the_news_server_gives_nothing_says_so(
    alice, engine, conn, monkeypatch, role, said
):
    def refuse(*args, **kwargs):
        raise EngineUnavailable(news_server.PROBLEM)

    _search(alice)
    monkeypatch.setattr(engine, "grab", refuse)
    conn.execute("UPDATE admin_users SET role = ? WHERE username = 'alice'", (role,))
    conn.commit()

    message = _ask(alice).json()["message"]

    assert message.startswith(said) and "Nothing was asked for" in message


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_a_copy_asked_while_the_titles_disk_is_away_says_to_ask_again_once_it_is_back(
    alice, engine, conn, monkeypatch, role
):
    def refuse(*args, **kwargs):
        raise LibraryAway("/media/films is not there")

    _search(alice)
    monkeypatch.setattr(engine, "grab", refuse)
    conn.execute("UPDATE admin_users SET role = ? WHERE username = 'alice'", (role,))
    conn.commit()

    message = _ask(alice).json()["message"]

    assert "disk" in message and "isn’t connected" in message
    assert "once it’s back" in message and "/media" not in message


def test_a_copy_asked_while_the_titles_disk_is_waking_says_to_try_in_a_minute(
    alice, engine, monkeypatch
):
    def refuse(*args, **kwargs):
        raise LibraryWaking("/media/films is slow")

    _search(alice)
    monkeypatch.setattr(engine, "grab", refuse)

    message = _ask(alice).json()["message"]

    assert "isn’t answering yet" in message and "in a minute" in message
    assert "connected" not in message


def test_asking_for_a_copy_makes_the_downloads_list_anew(alice):
    _search(alice)
    before = titles.built_generation()

    assert _ask(alice).status_code == 200
    assert titles.built_generation() > before


def test_a_picked_pack_whose_videos_name_no_episode_says_so(alice, engine, monkeypatch):
    def refuse(*args, **kwargs):
        raise NamesNoEpisode("Its videos cannot be told apart")

    _search(alice)
    monkeypatch.setattr(engine, "grab", refuse)

    assert "Its videos cannot be told apart. " in _ask(alice).json()["message"]


def test_the_engine_is_read_once_however_many_copies_are_followed(alice, engine, conn, monkeypatch):
    ids = engine.ids_of(SHOW)
    for language in ("en", "fr", "es"):
        language_copies.add(
            conn, username="alice", rating_key="201", season_key="210", scope="episode",
            language=language, service="sonarr", arr_id=ids.title, season_number=1,
            episode_id=ids.episodes[EpisodeRef(1, 7)], parts={"201": "501"}, lacked=["201"],
            release_languages=(language,), quality="", size_bytes=None,
        )  # fmt: skip
    reads = []
    queue = engine.queue
    monkeypatch.setattr(engine, "queue", lambda: reads.append(1) or queue())

    copies = _copies(alice)

    assert len(copies) == 3
    assert len(reads) == 1


def test_a_copy_in_another_language_is_the_asker_s_download(alice, conn):
    assert _ask_episode(alice).status_code == 200
    rows = conn.execute(
        "SELECT u.username, r.media_type, r.tmdb_id FROM user_download_requests r"
        " JOIN admin_users u ON u.id = r.user_id"
    ).fetchall()
    assert [tuple(r) for r in rows] == [("alice", "tv", 700)]


def test_the_household_s_languages_count_each_person_once_however_many_titles_they_chose(
    alice, bob, conn
):
    from mediaman.domain.tv.cast.tracks import Remembered
    from mediaman.web.repository import track_choices

    # Alice keeps Japanese on three anime; Bob and Carol set German audio, French subtitles.
    for key in ("1", "2", "3"):
        track_choices.save_choice(
            conn, "alice", key, Remembered(key, audio_lang="ja", subtitle="on", subtitle_lang="ja")
        )
    for name in ("bob", "carol"):
        conn.execute("INSERT OR IGNORE INTO admin_users (username, password_hash, created_at)"
                     " VALUES (?, 'x', datetime('now'))", (name,))  # fmt: skip
        track_choices.set_defaults(conn, name, track_choices.Defaults("de", "fr"))

    answer = alice.get("/api/watch/languages/201").json()

    assert answer["household_audio"] == ["de", "ja"]
    assert answer["household_subtitles"] == ["fr", "ja"]


@pytest.mark.parametrize(
    ("mode", "said"),
    [("on", current.STARTING), ("off", current.DOWNLOADS_OFF)],
    ids=["starting", "downloads off"],
)
def test_without_an_engine_running_no_copy_is_searched_and_the_refusal_says_why(
    alice, monkeypatch, mode, said
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(current, "_published", [None])

    resp = _search(alice)

    assert resp.status_code == 503 and resp.json()["message"] == said
    assert _ask(alice).status_code == 503
    assert _copies(alice) == []


def test_until_the_copies_are_moved_to_the_engines_ids_no_copy_is_searched(
    alice, conn, monkeypatch
):
    conn.execute("DELETE FROM engine_meta WHERE key = 'arr_rekeyed_at'")
    conn.commit()
    monkeypatch.setattr(current, "_published", [_Boom()])

    resp = _search(alice)

    assert resp.status_code == 409 and resp.json()["message"] == swap.NOT_READY


def test_with_downloads_off_a_copy_asked_long_ago_is_still_given_up_on_a_view(
    alice, conn, monkeypatch
):
    conn.execute(
        "INSERT INTO language_copies (username, rating_key, scope, language, service, arr_id,"
        " release_languages, quality, asked_at, state)"
        " VALUES ('alice', '201', 'episode', 'en', 'sonarr', 1, '[]', '', ?, 'asked')",
        ((datetime.now(UTC) - timedelta(days=20)).isoformat(),),
    )
    conn.commit()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

    assert _copies(alice) == []
    rows = conn.execute("SELECT state FROM language_copies").fetchall()
    assert [tuple(r) for r in rows] == [("gone",)]


def test_a_copy_put_in_is_not_called_failed_for_a_later_failure(alice, engine):
    _ask_episode(alice)
    engine.finish(_going(engine))
    later = next(r for r in engine.search_releases(SHOW, 1, 7) if "JAPANESE" in r.name)
    engine.fail(engine.grab(later, replace_existing=True), "broken")

    assert "failed" not in [c["status"] for c in _copies(alice)]


def test_a_copy_that_failed_just_before_it_was_noted_says_it_failed(alice, engine, monkeypatch):
    # Noted a little after the engine's clock, which dates the failure.
    noted = datetime.now(UTC) + timedelta(seconds=80)
    monkeypatch.setattr(language_copies, "now_iso", lambda: noted.isoformat())
    _ask_episode(alice)

    engine.fail(_going(engine), "broken")

    assert [c["status"] for c in _copies(alice)] == ["failed"]


def _unreadable(*args, **kwargs):
    raise EngineError("the engine's store is locked")


@pytest.mark.parametrize("method", ["title_for", "ids_of"])
def test_an_engine_that_cannot_be_read_refuses_in_plain_words(alice, engine, monkeypatch, method):
    asked = _ask_episode(alice)
    assert asked.status_code == 200, asked.text
    monkeypatch.setattr(engine, method, _unreadable)

    resp = _search(alice)

    assert resp.status_code == 502 and "download engine" in resp.json()["message"]
    # The copies asked for are still listed.
    _copies(alice)


def test_a_copy_held_for_room_that_is_on_its_way_reads_as_importing(alice, conn, engine):
    _ask_episode(alice)
    ref = _going(engine)
    engine.hold(ref, "no_room: 4000 bytes needed, 0 free")
    (key,) = [q.key for q in engine.queue() if q.ref == ref]
    assert [c["status"] for c in _copies(alice)] == ["stuck"]

    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, for_title, for_key)"
        " VALUES ('/tv', 'limit', 'x', ?)",
        (f"tv:{key.tmdb_id}",),
    )
    conn.commit()

    assert [c["status"] for c in _copies(alice)] == ["waiting_for_space"]


def test_a_copy_a_person_picked_is_taken_as_picked_by_hand(alice, engine, monkeypatch):
    asked = []
    grab = engine.grab

    def taken(release, **how):
        asked.append(how)
        return grab(release, **how)

    _search(alice)
    monkeypatch.setattr(engine, "grab", taken)

    assert _ask(alice).status_code == 200
    assert [how.get("picked") for how in asked] == [True]


@pytest.mark.parametrize(
    ("role", "said"),
    [("admin", "Check its permissions."), ("viewer", "An admin has to look at it.")],
)
def test_a_copy_asked_while_the_titles_folder_takes_no_writing_says_that(
    alice, engine, conn, monkeypatch, role, said
):
    def refuse(*args, **kwargs):
        raise LibraryAsks("/media/films is empty", Asks("films", "settings"))

    _search(alice)
    monkeypatch.setattr(engine, "grab", refuse)
    conn.execute("UPDATE admin_users SET role = ? WHERE username = 'alice'", (role,))
    conn.commit()

    message = _ask(alice).json()["message"]

    assert message == (f"mediaman can’t write to the films folder. {said} Nothing was asked for.")
