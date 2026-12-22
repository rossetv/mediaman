"""Asking for a title, and for a fresh copy of one, while the download engine is on."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain import arr_or_engine
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.engine.api import (
    EngineUnavailable,
    EpisodeRef,
    Release,
    TitleKey,
    TitleStatus,
)
from mediaman.domain.engine.config_store import set_library_settings
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.library.store import add_root_folder
from mediaman.domain.media_actions import requests as svc
from mediaman.domain.media_actions.seasons import SeasonPicks
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.repository import asked
from tests.helpers.factories import insert_audit_log

_KEY = "a" * 64
_RADARR = "mediaman.domain.media_actions.requests.build_radarr_from_db"
_SONARR = "mediaman.domain.media_actions.requests.build_sonarr_from_db"
NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = NOW.date() - timedelta(days=30)
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)


class _Boom:
    def __getattr__(self, name: str):
        raise AssertionError(f"the engine was asked for {name}")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    for limiter in (svc.DOWNLOAD_ADMIN_LIMITER, svc.DOWNLOAD_IP_LIMITER, svc.REDOWNLOAD_LIMITER):
        limiter.reset()
    svc._reset_download_dedup_for_tests()
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    monkeypatch.setattr(arr_or_engine, "_published", [None])
    monkeypatch.setattr(svc.TmdbClient, "from_db", classmethod(lambda *_a, **_k: None))


@pytest.fixture
def users(conn):
    create_user(conn, "boss", "password1234", enforce_policy=False)
    create_user(conn, "guest", "password1234", role="viewer", enforce_policy=False)


@pytest.fixture
def no_arr():
    with patch(_RADARR) as radarr, patch(_SONARR) as sonarr:
        yield radarr, sonarr
    radarr.assert_not_called()
    sonarr.assert_not_called()


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    engine.know_show(
        SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST], 3: [PAST]}
    )
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(arr_or_engine, "_published", [engine])
    return engine


def _add(conn, **kw):
    args = {
        "kind": "movie",
        "tmdb_id": FILM.tmdb_id,
        "seasons": None,
        "user": "boss",
        "via": "web",
        "title": "Paper Lanterns",
        "secret_key": _KEY,
    }
    return svc.add_title(conn, **{**args, **kw})


def _show(conn, picks: SeasonPicks | None = None, user: str = "boss"):
    return _add(conn, kind="tv", tmdb_id=SHOW.tmdb_id, title="Salt Road", seasons=picks, user=user)


def _status(engine: FakeEngine, key: TitleKey) -> TitleStatus | None:
    found = engine.states([key]).get(key)
    return found.status if found else None


def _wanted(engine: FakeEngine) -> set[int]:
    return {s.number for s in engine.states([SHOW])[SHOW].seasons if s.wanted}


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_off_and_shadow_ask_radarr_and_never_the_engine(conn, users, monkeypatch, mode):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = None
    with patch(_RADARR, return_value=radarr):
        result = _add(conn)
    assert result.outcome == "added"
    radarr.add_movie.assert_called_once()


def test_while_the_engine_starts_an_ask_says_so_and_no_arr_is_asked(
    conn, users, monkeypatch, no_arr
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    result = _add(conn)
    assert (result.ok, result.status, result.message) == (False, 503, arr_or_engine.STARTING)


def test_a_film_asked_for_is_wanted_by_the_engine_and_noted_for_the_person(
    conn, users, fake, no_arr
):
    result = _add(conn)
    assert (result.outcome, result.ok) == ("added", True)
    assert _status(fake, FILM) is TitleStatus.QUEUED
    row = conn.execute(
        "SELECT service, tmdb_id FROM download_notifications WHERE username='boss'"
    ).fetchone()
    assert tuple(row) == ("radarr", FILM.tmdb_id)
    asked = "SELECT COUNT(*) FROM user_download_requests WHERE tmdb_id=?"
    assert conn.execute(asked, (FILM.tmdb_id,)).fetchone()[0] == 1


def test_who_asked_for_what_reads_back_from_an_engine_add(conn, users, fake):
    _add(conn)
    _show(conn)
    found = {(r.kind, r.tmdb_id) for r in asked.requests_of(conn, "boss")}
    assert found == {("movie", FILM.tmdb_id), ("tv", SHOW.tmdb_id)}


@pytest.mark.parametrize(
    ("user", "said"), [("guest", "Downloads aren’t answering"), ("boss", "an indexer")]
)
def test_what_the_engine_said_when_it_cannot_answer_is_told_to_admins_alone(
    conn, users, fake, monkeypatch, user, said
):
    def down(*_a, **_k):
        raise EngineUnavailable("an indexer is not answering")

    monkeypatch.setattr(fake, "add_title", down)
    result = _add(conn, user=user)
    assert result.status == 503
    assert result.message.startswith(said)


def test_a_film_the_engine_already_wants_is_already_there(conn, users, fake):
    fake.add_title(FILM)
    result = _add(conn)
    assert (result.outcome, result.status) == ("already_there", 409)


def test_a_film_evicted_is_wanted_again_when_a_person_asks(conn, users, fake):
    fake.add_title(FILM)
    fake.forget_files(FILM)
    assert _status(fake, FILM) is TitleStatus.NOT_WANTED
    assert _add(conn).outcome == "added"
    assert _status(fake, FILM) is TitleStatus.QUEUED


def test_a_title_the_engine_cannot_look_up_is_not_found(conn, users, fake):
    result = _add(conn, tmdb_id=999)
    assert (result.ok, result.status) == (False, 404)


def test_a_show_is_added_with_only_the_seasons_picked(conn, users, fake, no_arr):
    result = _show(conn, SeasonPicks(monitored_seasons=[1, 2], search_seasons=[2]))
    assert result.outcome == "added"
    assert _wanted(fake) == {2}
    row = conn.execute("SELECT service, tvdb_id FROM download_notifications").fetchone()
    assert tuple(row) == ("sonarr", 9701)


def test_no_season_picked_is_refused(conn, users, fake):
    result = _show(conn, SeasonPicks(monitored_seasons=[], search_seasons=None))
    assert (result.ok, result.status) == (False, 400)
    assert fake.states([SHOW]) == {}


def test_a_season_added_to_a_show_the_engine_tracks_is_asked_for_and_recorded(conn, users, fake):
    fake.add_title(SHOW, frozenset({1}))
    result = _show(conn, SeasonPicks(search_seasons=[1, 3]))
    results = {s["number"]: s["result"] for s in result.extra["seasons"]}
    assert results == {1: "already_asked", 3: "asked"}
    assert _wanted(fake) == {1, 3}


def _deleted_by_hand(conn, season: int) -> None:
    audit = insert_audit_log(conn, media_item_id="602", action="deleted", actor="boss")
    conn.execute(
        "INSERT INTO deleted_media (audit_id, media_type, tvdb_id, season_number, title)"
        " VALUES (?, 'tv_season', 9701, ?, 'Salt Road')",
        (audit, season),
    )
    conn.commit()


def test_a_viewer_may_not_bring_back_a_season_an_admin_deleted(conn, users, fake):
    fake.add_title(SHOW, frozenset({1}))
    _deleted_by_hand(conn, 2)
    result = _show(conn, SeasonPicks(search_seasons=[2]), user="guest")
    assert (result.ok, result.status) == (False, 403)
    assert _wanted(fake) == {1}


def test_an_admin_brings_back_a_season_an_admin_deleted(conn, users, fake):
    fake.add_title(SHOW, frozenset({1}))
    _deleted_by_hand(conn, 2)
    assert _show(conn, SeasonPicks(search_seasons=[2])).ok
    assert _wanted(fake) == {1, 2}


def test_a_whole_show_the_engine_tracks_is_already_there(conn, users, fake):
    fake.add_title(SHOW, frozenset({1}))
    assert _show(conn).status == 409
    assert _wanted(fake) == {1}


def _anime_tmdb(monkeypatch) -> None:
    tmdb = MagicMock()
    tmdb.details.return_value = {"genres": [{"name": "Animation"}], "origin_country": ["JP"]}
    monkeypatch.setattr(svc.TmdbClient, "from_db", classmethod(lambda *_a, **_k: tmdb))


def _set_up_anime_library(conn) -> None:
    root = add_root_folder(conn, "anime", "/library/anime", NOW.isoformat())
    set_library_settings(conn, "7", kind="anime", root_folder_id=root)


def test_a_show_tmdb_calls_japanese_animation_goes_to_the_anime_library(
    conn, users, fake, monkeypatch
):
    _anime_tmdb(monkeypatch)
    _set_up_anime_library(conn)
    _show(conn)
    title = fake.title_for("tv", tmdb_id=SHOW.tmdb_id)
    assert title is not None and title.anime


def test_an_anime_show_is_added_as_any_show_when_no_anime_library_is_set_up(
    conn, users, fake, monkeypatch
):
    _anime_tmdb(monkeypatch)
    assert _show(conn).status == 200
    title = fake.title_for("tv", tmdb_id=SHOW.tmdb_id)
    assert title is not None and not title.anime


@pytest.mark.parametrize(
    ("user", "said"), [("boss", "TMDB did not answer"), ("guest", "Downloads aren’t answering")]
)
def test_an_anime_add_the_engine_cannot_do_now_is_refused_not_filed_as_tv(
    conn, users, fake, monkeypatch, user, said
):
    _anime_tmdb(monkeypatch)
    _set_up_anime_library(conn)
    real = fake.add_title

    def add(key, seasons=None, *, anime=False):
        if anime:
            raise EngineUnavailable("TMDB did not answer: timed out")
        return real(key, seasons, anime=anime)

    monkeypatch.setattr(fake, "add_title", add)
    result = _show(conn, user=user)
    assert result.status == 503
    assert result.message.startswith(said)
    assert fake.title_for("tv", tmdb_id=SHOW.tmdb_id) is None


def test_a_show_tmdb_cannot_describe_is_not_taken_for_anime(conn, users, fake):
    _show(conn)
    title = fake.title_for("tv", tmdb_id=SHOW.tmdb_id)
    assert title is not None and not title.anime


# --- a fresh copy ---------------------------------------------------------------------------


def _again(conn, role: str = "admin", **ref):
    return svc.redownload(
        conn,
        svc.ItemRef(title="Salt Road", **ref),
        user="boss" if role == "admin" else "guest",
        role=role,
        via="web",
        secret_key=_KEY,
    )


def test_a_fresh_copy_of_an_evicted_film_is_wanted_again(conn, users, fake, no_arr):
    fake.add_title(FILM)
    fake.forget_files(FILM)
    result = _again(conn, tmdb_id=FILM.tmdb_id)
    assert result.ok
    assert _status(fake, FILM) is TitleStatus.QUEUED
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='re_downloaded'").fetchone()[0]


def test_a_fresh_copy_of_a_season_of_a_show_it_does_not_track_adds_it_by_mediamans_ids(
    conn, users, fake
):
    audit_id = log_audit(conn, "601", "deleted", "for:Salt Road")
    record_deleted_media(
        conn,
        audit_id,
        media_type="tv_season",
        tmdb_id=601,
        tvdb_id=9701,
        season_number=2,
        title="Salt Road",
    )
    conn.commit()
    result = _again(conn, tvdb_id=9701, season_number=2)
    assert result.ok
    assert _wanted(fake) == {2}


def test_a_fresh_copy_of_a_season_no_id_names_is_not_found(conn, users, fake):
    result = _again(conn, tvdb_id=4242, season_number=2)
    assert (result.ok, result.status) == (False, 404)


def test_a_fresh_copy_of_a_season_the_engine_holds_whole_is_refused(conn, users, fake):
    fake.add_title(SHOW, frozenset({1}))
    release = Release(
        key=SHOW,
        guid="s1",
        indexer_id=1,
        indexer="Indexer A",
        name="Salt.Road.S01E01.1080p.WEB-DL-s1",
        quality="WEBDL-1080p",
        size_bytes=1_000,
        age_days=2,
        episodes=(EpisodeRef(1, 1),),
    )
    fake.offer(release)
    fake.finish(fake.grab(release))
    result = _again(conn, tvdb_id=9701, season_number=1)
    assert (result.ok, result.status) == (False, 409)


def test_a_fresh_copy_in_shadow_asks_radarr_and_never_the_engine(conn, users, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = {"id": 5, "monitored": False}
    with patch(_RADARR, return_value=radarr):
        assert _again(conn, tmdb_id=FILM.tmdb_id).ok
    radarr.remonitor_movie.assert_called_once_with(5)


def test_a_fresh_copy_while_the_engine_starts_says_so(conn, users, monkeypatch, no_arr):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    result = _again(conn, tmdb_id=FILM.tmdb_id)
    assert (result.ok, result.status, result.message) == (False, 503, arr_or_engine.STARTING)
