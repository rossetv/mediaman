"""The shared service for asking for a title and for a fresh copy of one."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.downloads.notifications import (
    check_download_notifications,
    record_download_notification,
    remember_tvdb_id,
)
from mediaman.domain.downloads.request_updates import send_request_updates
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    EngineUnavailable,
    EpisodeRef,
    Release,
    TitleKey,
    TitleStatus,
)
from mediaman.domain.engine.config_store import add_client, add_indexer
from mediaman.domain.engine.library.store import add_movie
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.library.scanner.repository.media_items import upsert_media_item
from mediaman.domain.media_actions import requests as svc
from mediaman.domain.media_actions.seasons import SeasonPicks
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.repository import asked
from mediaman.web.repository.delete_intents import _record_delete_intent
from tests.helpers.factories import insert_audit_log, insert_media_item
from tests.helpers.fake_engine import FakeEngine

_KEY = "a" * 64
NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = NOW.date() - timedelta(days=30)
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    for limiter in (svc.DOWNLOAD_ADMIN_LIMITER, svc.DOWNLOAD_IP_LIMITER, svc.REDOWNLOAD_LIMITER):
        limiter.reset()
    svc._reset_download_dedup_for_tests()
    monkeypatch.setattr(current, "_published", [None])
    monkeypatch.setattr(TmdbClient, "from_db", classmethod(lambda *_a, **_k: None))


@pytest.fixture
def users(conn):
    # Downloads set up, so requests are answered as on a working install.
    add_indexer(conn, _KEY, name="A", base_url="http://indexer.test", api_key="k", now="now")
    add_client(conn, _KEY, kind="nzbget", name="N", url="http://nzbget.test", password="p")
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('tmdb_read_token', 't', 0, 'now')"
    )
    conn.commit()
    create_user(conn, "boss", "password1234", enforce_policy=False)
    create_user(conn, "guest", "password1234", role="viewer", enforce_policy=False)


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    engine.know_show(
        SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST], 3: [PAST]}
    )
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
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


@pytest.mark.parametrize(
    ("mode", "said"),
    [("off", current.DOWNLOADS_OFF), ("on", current.STARTING)],
)
def test_an_ask_that_cannot_be_made_says_why_notes_nothing_and_may_be_sent_again(
    conn, users, monkeypatch, mode, said
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    for _ in range(2):
        result = _add(conn, user="guest")
        assert (result.ok, result.status, result.message) == (False, 503, said)
    assert conn.execute("SELECT COUNT(*) FROM user_download_requests").fetchone()[0] == 0


def test_a_film_asked_for_is_wanted_by_the_engine_and_noted_for_the_person(conn, users, fake):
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


def test_with_no_indexer_a_viewer_is_told_an_admin_has_to_finish_setting_up(conn, users, fake):
    conn.execute("DELETE FROM engine_indexers")
    conn.commit()
    viewer = _add(conn, user="guest")
    admin = _show(conn)
    assert viewer.ok and viewer.extra["setup"] in viewer.message
    assert "an admin has to finish setting up" in viewer.extra["setup"]
    assert "no indexer is set up (Settings > Downloads)" in admin.extra["setup"]


def test_two_things_lacking_on_one_settings_page_name_it_once(conn, users, fake):
    conn.execute("DELETE FROM engine_indexers")
    conn.execute("DELETE FROM engine_download_clients")
    conn.commit()

    said = _show(conn).extra["setup"]

    assert "no download client is set up (Settings > Downloads)" in said
    assert said.count("Settings > Downloads") == 1


def test_with_no_tmdb_key_a_viewer_is_not_told_downloads_are_unavailable(
    conn, users, fake, monkeypatch
):
    conn.execute("DELETE FROM settings WHERE key = 'tmdb_read_token'")
    conn.commit()

    def refuse(*_a, **_k):
        raise EngineUnavailable("no TMDB key is set, so a title cannot be looked up")

    monkeypatch.setattr(fake, "add_title", refuse)
    result = _add(conn, user="guest")
    assert "an admin has to finish setting up" in result.message
    assert result.extra["setup"] == result.message
    admin = _add(conn, limited=False)
    assert "no TMDB key is saved (Settings > Connections)" in admin.message


def _arrive(fake, key: TitleKey, *episodes: EpisodeRef) -> None:
    release = Release(
        key=key,
        guid=f"g{key.tmdb_id}{episodes}",
        indexer_id=1,
        indexer="Indexer A",
        name=f"Release.{key.tmdb_id}{episodes}",
        quality="WEBDL-1080p",
        size_bytes=1_000,
        age_days=2,
        episodes=episodes,
    )
    fake.offer(release)
    fake.finish(fake.grab(release))


def _to_be_mailed(conn) -> list[tuple[str, int | None]]:
    rows = conn.execute("SELECT username, season_number FROM download_notifications ORDER BY id")
    return [tuple(r) for r in rows]


@pytest.mark.parametrize("kind", ["movie", "tv"])
def test_a_second_person_asking_for_a_title_on_its_way_is_noted_and_mailed_too(
    conn, users, fake, kind
):
    ask = _add if kind == "movie" else lambda conn, **kw: _show(conn, **kw)
    ask(conn)
    result = ask(conn, user="guest")
    assert (result.outcome, result.ok, result.status) == ("already_there", True, 200)
    # What the pages go by to say so, where an ask of their own says it is queued.
    assert result.extra == {"joined": True}
    assert _to_be_mailed(conn) == [("boss", None), ("guest", None)]
    assert _asked_count(conn) == 2
    assert len(asked.requests_of(conn, "guest")) == 1


def test_a_film_in_the_library_is_already_added_and_nothing_is_to_be_mailed(conn, users, fake):
    fake.add_title(FILM)
    _arrive(fake, FILM)
    marked: list[bool] = []
    result = _add(conn, user="guest", mark=lambda: marked.append(True))
    assert (result.outcome, result.status, marked) == ("already_there", 409, [True])
    assert _to_be_mailed(conn) == []


@pytest.mark.parametrize("user", ["boss", "guest"])
def test_a_film_evicted_for_room_is_wanted_again_when_anyone_asks(conn, users, fake, user):
    fake.add_title(FILM)
    fake.forget_files(FILM)
    _evicted(conn, "evicted")
    assert _add(conn, user=user).outcome == "added"
    assert _status(fake, FILM) is TitleStatus.QUEUED


@pytest.mark.parametrize("tracked", [True, False])
def test_a_viewers_press_does_not_bring_back_a_film_an_admin_deleted(conn, users, fake, tracked):
    if tracked:
        fake.add_title(FILM)
        fake.forget_files(FILM)
    _evicted(conn, "deleted", actor="boss")
    result = _add(conn, user="guest")
    assert (result.ok, result.status) == (False, 403)
    assert _status(fake, FILM) in (None, TitleStatus.NOT_WANTED)
    assert _asked_count(conn) == 0


def test_an_admins_press_brings_back_a_film_an_admin_deleted_for_everyone(conn, users, fake):
    fake.add_title(FILM)
    fake.forget_files(FILM)
    _evicted(conn, "deleted", actor="boss")
    assert _add(conn).outcome == "added"
    assert _status(fake, FILM) is TitleStatus.QUEUED
    # Stopped since: it is no longer the deletion that keeps it away.
    fake.set_wanted(FILM, False)
    assert _add(conn, user="guest").outcome == "added"


def test_a_title_the_engine_cannot_look_up_is_not_found(conn, users, fake):
    result = _add(conn, tmdb_id=999)
    assert (result.ok, result.status) == (False, 404)


def test_a_show_is_added_with_only_the_seasons_picked(conn, users, fake):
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


def test_asking_for_a_whole_show_with_only_a_season_wanted_gets_the_rest(conn, users, fake):
    fake.add_title(SHOW, frozenset({1}))
    result = _show(conn, user="guest")
    assert (result.outcome, result.ok) == ("added", True)
    assert _wanted(fake) == {1, 2, 3}
    assert _to_be_mailed(conn) == [("guest", None)]


def test_a_viewer_asking_for_a_whole_show_gets_all_but_what_an_admin_deleted(conn, users, fake):
    fake.add_title(SHOW, frozenset({1}))
    _deleted_by_hand(conn, 2)
    result = _show(conn, user="guest")
    assert result.outcome == "added"
    assert "Season 2 was deleted by an admin" in result.message
    assert _wanted(fake) == {1, 3}
    again = _show(conn, user="boss")
    assert again.outcome == "added"
    assert _wanted(fake) == {1, 2, 3}


def test_a_whole_show_of_which_only_deleted_seasons_are_missing_is_refused(conn, users, fake):
    fake.add_title(SHOW, frozenset({1}))
    _arrive(fake, SHOW, EpisodeRef(1, 1))
    _deleted_by_hand(conn, 2)
    _deleted_by_hand(conn, 3)
    result = _show(conn, user="guest")
    assert (result.ok, result.status) == (False, 403)
    fake.add_episodes(SHOW.tmdb_id, 4, [PAST])
    assert _wanted(fake) == {1}


def test_a_viewers_ask_for_a_film_that_is_here_does_not_switch_it_back_on(conn, users, fake):
    _add(conn)
    _arrive(fake, FILM)
    fake.set_wanted(FILM, False)
    asked = []
    fake.add_title = lambda *a, **k: asked.append(a)
    assert _add(conn, user="guest").outcome == "already_there"
    assert asked == []


def test_a_viewers_ask_for_a_whole_show_leaves_alone_what_is_here_or_already_coming(
    conn, users, fake
):
    fake.add_episodes(SHOW.tmdb_id, 4, [PAST])
    fake.add_title(SHOW, frozenset({1, 2, 3}))
    for season in (1, 2):
        _arrive(fake, SHOW, EpisodeRef(season, 1))
    fake.set_wanted(SHOW, False, frozenset({2}))
    asked = []
    add = fake.add_title
    fake.add_title = lambda key, seasons, **k: asked.append(seasons) or add(key, seasons, **k)
    assert _show(conn, user="guest").ok
    # 1 is wanted and here, 2 is here and switched off, 3 is on its way.
    assert asked == [frozenset({4})]
    assert _wanted(fake) == {1, 3, 4}


@pytest.mark.parametrize("kind", ["movie", "tv"])
def test_what_is_being_deleted_is_not_said_to_be_here(conn, users, fake, kind):
    media = FILM if kind == "movie" else SHOW
    fake.add_title(media, None if kind == "movie" else frozenset({1}))
    _arrive(fake, media, *(() if kind == "movie" else (EpisodeRef(1, 1),)))
    insert_media_item(
        conn, id="m1", title="Paper Lanterns", media_type="movie" if kind == "movie" else "tv_season",
        season_number=None if kind == "movie" else 1, show_title="Salt Road",
    )  # fmt: skip
    conn.execute("UPDATE media_items SET tmdb_id = ?", (media.tmdb_id,))
    conn.commit()
    _record_delete_intent(conn, "m1", "x", {})

    for user in ("guest", "boss"):
        if kind == "movie":
            result = _add(conn, user=user)
        else:
            result = _show(conn, SeasonPicks(search_seasons=[1]), user=user)
        assert (result.outcome, result.status) == ("refused", 409)
        assert "about to be deleted" in result.message
    assert _asked_count(conn) == 0


@pytest.mark.parametrize("evicted", [False, True])
def test_a_whole_show_with_a_season_kept_out_still_follows_the_later_ones(
    conn, users, fake, evicted
):
    fake.add_title(SHOW, frozenset({1}))
    if evicted:
        fake.forget_files(SHOW)
    _deleted_by_hand(conn, 2)
    assert _show(conn, user="guest").ok
    fake.add_episodes(SHOW.tmdb_id, 4, [PAST])
    assert _wanted(fake) == {1, 3, 4}


def test_a_second_asker_of_a_new_show_still_being_read_is_noted_and_mailed_too(
    conn, users, fake, monkeypatch
):
    fake.know_show(602, "New Tides", tvdb_id=9702, seasons={})
    fake.add_title(TitleKey("tv", 602))
    # The other ask's add lands after this one has looked for the show.
    monkeypatch.setattr(fake, "title_for", lambda *a, **k: None)
    result = _add(conn, kind="tv", tmdb_id=602, title="New Tides", user="guest")
    assert (result.outcome, result.ok) == ("already_there", True)
    assert _to_be_mailed(conn) == [("guest", None)]
    assert _asked_count(conn) == 1


@pytest.mark.parametrize("kind", ["movie", "tv"])
def test_a_new_titles_ask_is_on_record_while_the_title_is_read(
    conn, users, fake, monkeypatch, kind
):
    add = fake.add_title
    on_record = []

    def reading(*args, **kwargs):
        # What a restart now would leave.
        on_record.append((_to_be_mailed(conn), _asked_count(conn)))
        return add(*args, **kwargs)

    monkeypatch.setattr(fake, "add_title", reading)
    assert (_add(conn, user="guest") if kind == "movie" else _show(conn, user="guest")).ok
    assert on_record == [([("guest", None)], 1)]
    assert _to_be_mailed(conn) == [("guest", None)]
    assert _asked_count(conn) == 1


def test_a_new_titles_ask_that_fails_leaves_nothing_on_record(conn, users, fake, monkeypatch):
    def down(*_a, **_k):
        raise EngineUnavailable("TMDB did not answer")

    monkeypatch.setattr(fake, "add_title", down)
    assert not _add(conn, user="guest").ok
    assert (_to_be_mailed(conn), _asked_count(conn)) == ([], 0)


def test_an_eviction_after_an_admins_delete_failed_is_anyones_to_undo(conn, users, fake):
    fake.add_title(FILM)
    fake.forget_files(FILM)
    conn.execute(
        "INSERT INTO delete_intents (media_item_id, target_id, started_at,"
        " completed_at, last_error) VALUES ('10', '10', 'then', 'then', 'disk busy')"
    )
    _evicted(conn, "deleted")
    assert _add(conn, user="guest").outcome == "added"


def test_a_whole_show_evicted_is_all_wanted_again(conn, users, fake):
    fake.add_title(SHOW)
    fake.forget_files(SHOW)
    assert _show(conn).outcome == "added"
    assert _wanted(fake) == {1, 2, 3}


# --- a fresh copy ---------------------------------------------------------------------------


def _again(conn, role: str = "admin", **ref):
    return svc.redownload(
        conn,
        svc.ItemRef(title="Salt Road", **ref),
        user="boss" if role == "admin" else "guest",
        role=role,
        via="web",
    )


def test_a_fresh_copy_of_an_evicted_film_is_wanted_again(conn, users, fake):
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


def test_a_fresh_copy_while_the_engine_starts_says_so(conn, users, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    result = _again(conn, tmdb_id=FILM.tmdb_id)
    assert (result.ok, result.status, result.message) == (False, 503, current.STARTING)


# --- what is noted, and the limits ----------------------------------------------------------


def _asked_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM user_download_requests").fetchone()[0]


def test_an_add_is_on_the_audit_trail_with_who_asked_and_by_what_door(conn, users, fake):
    _add(conn, via="claude")
    detail, actor = conn.execute(
        "SELECT detail, actor FROM audit_log WHERE action='downloaded'"
    ).fetchone()
    assert detail == f"Added film 'Paper Lanterns' by boss via claude [tmdb:{FILM.tmdb_id}]"
    assert actor == "boss"


@pytest.mark.parametrize(("ask_held", "noted"), [(True, 1), (False, 0)])
def test_a_held_title_is_the_askers_unless_the_caller_opts_out(conn, users, fake, ask_held, noted):
    fake.add_title(FILM)
    _arrive(fake, FILM)
    assert _add(conn, ask_held=ask_held).status == 409
    assert _asked_count(conn) == noted
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0


def test_the_same_ask_twice_at_once_is_already_requested(conn, users, fake):
    assert _add(conn).ok
    second = _add(conn)
    assert (second.outcome, second.reason, second.status) == ("already_requested", "duplicate", 429)


def test_a_person_over_twenty_asks_a_minute_is_refused(conn, users, fake):
    for n in range(21):
        fake.know_movie(100 + n, f"Film {n}", year=2024)
    results = [_add(conn, tmdb_id=100 + n) for n in range(21)]
    assert all(r.ok for r in results[:20])
    assert (results[20].outcome, results[20].reason) == ("refused", "rate_limited")


@pytest.mark.parametrize(("status", "noted"), [(409, 1), (422, 0)])
def test_a_refused_season_ask_is_the_askers_only_when_it_is_already_there(
    conn, users, fake, monkeypatch, status, noted
):
    refused = svc._no("refused", "seasons", "Nope.", status)
    monkeypatch.setattr(svc, "_ask_engine", lambda *a, **k: refused)
    _show(conn, SeasonPicks(search_seasons=[1]))
    assert _asked_count(conn) == noted


def _evicted(conn, action: str, actor: str | None = None) -> None:
    audit_id = log_audit(conn, "10", action, "for:Quiet Engines", actor=actor)
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie",
        tmdb_id=FILM.tmdb_id,
        tvdb_id=None,
        season_number=None,
        title="Paper Lanterns",
    )
    conn.commit()


def test_a_viewer_gets_a_fresh_copy_of_an_evicted_film(conn, users, fake):
    _evicted(conn, "evicted")
    assert _again(conn, "viewer", tmdb_id=FILM.tmdb_id).ok
    assert _status(fake, FILM) is TitleStatus.QUEUED


def test_a_viewer_may_not_bring_back_a_film_an_admin_deleted(conn, users, fake):
    _evicted(conn, "deleted")
    result = _again(conn, "viewer", tmdb_id=FILM.tmdb_id)
    assert (result.ok, result.status, result.error) == (False, 403, "admins_only")
    assert fake.states([FILM]) == {}


def test_a_viewer_may_not_bring_back_a_season(conn, users, fake):
    result = _again(conn, "viewer", tvdb_id=9701, season_number=2)
    assert (result.ok, result.status) == (False, 403)


def test_a_fresh_copy_with_no_title_is_refused_before_anything_is_asked(conn, users, fake):
    result = svc.redownload(
        conn,
        svc.ItemRef(title="  ", tmdb_id=FILM.tmdb_id),
        user="boss",
        role="admin",
        via="claude",
    )
    assert (result.ok, result.status, result.message) == (False, 400, "No title provided")
    assert fake.states([FILM]) == {}


def test_a_note_that_cannot_be_written_takes_the_whole_record_with_it(conn, users, fake):
    conn.execute(
        "CREATE TRIGGER no_audit BEFORE INSERT ON audit_log "
        "BEGIN SELECT RAISE(ABORT, 'refused'); END"
    )
    # The engine took the add, so the answer still says it was asked for.
    assert _add(conn).ok
    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM download_notifications").fetchone()[0] == 0


def _drop_the_indexer(conn):
    conn.execute("DELETE FROM engine_indexers")
    conn.commit()


@pytest.mark.parametrize("seasons", [[3], [1, 3]])
def test_seasons_added_while_nothing_can_search_say_so(conn, users, fake, seasons):
    fake.add_title(SHOW, frozenset({1}))
    _drop_the_indexer(conn)
    result = _show(conn, SeasonPicks(search_seasons=seasons), user="guest")
    assert result.ok and result.extra["setup"] in result.message


def test_a_title_already_waiting_says_why_it_still_waits(conn, users, fake):
    fake.add_title(FILM)
    _drop_the_indexer(conn)
    result = _add(conn, user="guest")
    assert (result.status, result.extra["setup"] in result.message) == (200, True)


def test_a_bring_back_says_why_it_cannot_be_searched_for(conn, users, fake):
    fake.add_title(FILM)
    fake.forget_files(FILM)
    _drop_the_indexer(conn)
    result = _again(conn, tmdb_id=FILM.tmdb_id)
    assert result.ok and result.setup is not None and result.setup in result.message


def test_a_missing_tmdb_key_does_not_hold_back_a_title_already_tracked(conn, users, fake):
    fake.add_title(FILM)
    fake.forget_files(FILM)
    conn.execute("DELETE FROM settings WHERE key = 'tmdb_read_token'")
    conn.commit()
    result = _again(conn, tmdb_id=FILM.tmdb_id)
    assert (result.ok, result.setup) == (True, None)


# --- an ask a read did not see to its end ----------------------------------------------------


@pytest.fixture
def cut_short(conn, fake):
    """Leave what a restart during the read of a new title leaves."""
    kept = []

    def cut(kind, tmdb_id, title, seasons, user="guest"):
        read = svc.noted_while_read(conn, fake, kind, tmdb_id, title, "", user, seasons)
        read.__enter__()
        kept.append(((kind, tmdb_id), read))  # dropped, it would be closed as a finished read is
        svc._reading.clear()  # a new process reads nothing

    yield cut
    for key, read in kept:
        svc._reading.append(key)
        read.__exit__(None, None, None)


def _sync(conn):
    check_download_notifications(conn, _KEY)


def test_a_season_ask_cut_short_by_a_restart_is_carried_out_as_asked(conn, users, fake, cut_short):
    cut_short("tv", SHOW.tmdb_id, "Salt Road", [2])
    _sync(conn)
    assert _wanted(fake) == {2}
    assert _to_be_mailed(conn) == [("guest", 2)]
    # Taken back, it stops what it brought and no more.
    noted = conn.execute(
        "SELECT started, started_seasons, asked_seasons FROM user_download_requests"
    )
    assert [tuple(r) for r in noted] == [(1, "[2]", "[2]")]
    fake.set_wanted(SHOW, False)
    _sync(conn)
    assert _wanted(fake) == set()  # carried out once


def test_a_whole_show_ask_a_restart_cut_short_mid_read_is_still_what_made_it_wanted(
    conn, users, fake, cut_short
):
    cut_short("tv", SHOW.tmdb_id, "Salt Road", None)
    fake.add_title(SHOW)  # the read had tracked it, wanted whole
    _sync(conn)
    noted = conn.execute(
        "SELECT started, started_seasons, asked_seasons FROM user_download_requests"
    )
    assert [tuple(r) for r in noted] == [(1, None, "[-1]")]


@pytest.mark.parametrize(("after", "theirs"), [(timedelta(0), 1), (timedelta(hours=1), 0)])
def test_a_film_tracked_long_after_the_ask_a_restart_cut_short_is_somebody_elses(
    conn, users, fake, cut_short, after, theirs
):
    cut_short("movie", FILM.tmdb_id, "Paper Lanterns", None)
    asked_at = conn.execute("SELECT created_at FROM download_notifications").fetchone()[0]
    tracked = (datetime.fromisoformat(asked_at) + after).isoformat()
    fake.add_title(FILM)
    add_movie(conn, tmdb_id=FILM.tmdb_id, title="Paper Lanterns", now=tracked)
    _sync(conn)
    noted = conn.execute("SELECT started FROM user_download_requests")
    assert [tuple(r) for r in noted] == [(theirs,)]


def test_a_press_after_a_restart_cut_an_ask_short_leaves_one_note(conn, users, fake, cut_short):
    cut_short("tv", SHOW.tmdb_id, "Salt Road", [2])
    assert _show(conn, SeasonPicks(search_seasons=[2]), user="guest").ok
    assert _wanted(fake) == {2}
    assert _to_be_mailed(conn) == [("guest", 2)]


def test_a_cut_short_ask_waits_for_seasons_not_read_yet(conn, users, fake, cut_short):
    fake.know_show(602, "New Tides", tvdb_id=9702, seasons={})
    fake.add_title(TitleKey("tv", 602), frozenset())
    cut_short_engine_title = fake.title_for
    fake.title_for = lambda *a, **k: None  # noted before the show was tracked
    cut_short("tv", 602, "New Tides", [1])
    fake.title_for = cut_short_engine_title
    _sync(conn)
    fake.know_show(602, "New Tides", tvdb_id=9702, seasons={1: [PAST]})
    _sync(conn)
    assert {s.number for s in fake.states([TitleKey("tv", 602)])[TitleKey("tv", 602)].seasons} == {
        1
    }
    assert fake.states([TitleKey("tv", 602)])[TitleKey("tv", 602)].seasons[0].wanted


def test_a_viewers_cut_short_ask_brings_back_no_film_an_admin_deleted_since(
    conn, users, fake, cut_short
):
    cut_short("movie", FILM.tmdb_id, "Paper Lanterns", None)
    _evicted(conn, "deleted", actor="boss")
    _sync(conn)
    assert fake.states([FILM]) == {}
    assert _to_be_mailed(conn) == []


def test_a_second_asker_is_not_lost_when_the_first_asks_read_then_fails(
    conn, users, fake, monkeypatch
):
    add = fake.add_title
    second = []

    def first_read(key, *args, **kwargs):
        monkeypatch.setattr(fake, "add_title", add)
        add(key, *args, **kwargs)  # the row is there while the title is read
        second.append(_add(conn, user="guest"))
        fake._titles.pop(key)
        raise EngineUnavailable("TMDB did not answer")

    monkeypatch.setattr(fake, "add_title", first_read)
    assert not _add(conn).ok
    assert second[0].ok
    _sync(conn)
    assert _status(fake, FILM) is TitleStatus.QUEUED
    assert _to_be_mailed(conn) == [("guest", None)]


def test_an_ask_not_taken_for_an_hour_tells_its_person_once_and_one_long_ago_is_not_tried(
    conn, users, fake, cut_short, monkeypatch
):
    mailer = MagicMock()
    monkeypatch.setattr("mediaman.domain.mail.provider.load_mailer", lambda _conn, _key: mailer)
    cut_short("tv", SHOW.tmdb_id, "Salt Road", [2, 3])
    conn.execute("UPDATE admin_users SET email = 'guest@example.com' WHERE username = 'guest'")
    conn.commit()
    asked = conn.execute("SELECT created_at FROM download_notifications").fetchone()[0]
    later = datetime.fromisoformat(asked).timestamp() + 3601
    for _ in range(2):
        send_request_updates(conn, _KEY, [], now=later)
    (mail,) = mailer.send.call_args_list
    assert mail.kwargs["to"] == "guest@example.com"
    assert mail.kwargs["subject"] == "Still looking: Salt Road"

    conn.execute("UPDATE download_notifications SET created_at = '2020-01-01T12:00:00+00:00'")
    conn.commit()
    _sync(conn)
    assert _status(fake, SHOW) is None


@pytest.mark.parametrize(
    ("picks", "told"), [(None, False), (SeasonPicks(search_seasons=[0]), True)]
)
def test_a_missing_special_is_waited_for_only_where_the_specials_are_asked_for(
    conn, users, fake, picks, told
):
    fake.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={0: [PAST, PAST], 1: [PAST]})
    fake.add_title(SHOW, frozenset({0, 1}))
    for number in (0, 1):
        release = Release(
            key=SHOW, guid=f"s{number}", indexer_id=1, indexer="A", quality="WEBDL-1080p",
            name=f"Salt.Road.S{number:02d}E01.1080p.WEB-DL", size_bytes=1_000, age_days=1,
            episodes=(EpisodeRef(number, 1),),
        )  # fmt: skip
        fake.offer(release)
        fake.finish(fake.grab(release))
    _drop_the_indexer(conn)

    result = _show(conn, picks, user="guest")

    assert (result.outcome, "setup" in result.extra) == ("already_there", told)


# The number Plex files Salt Road under, which is not the engine's.
PLEX_SHOW = TitleKey("tv", 777)


def _plex_files_it_as_777(conn, fake, *, tvdb_id: int | None = 9701, removed: bool = False):
    fake.know_show(PLEX_SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST]})
    if removed:
        audit_id = log_audit(conn, "80", "evicted", "keep_free:/media/tv")
        record_deleted_media(
            conn, audit_id, media_type="tv_season", tmdb_id=PLEX_SHOW.tmdb_id, tvdb_id=tvdb_id,
            season_number=2, title="Salt Road",
        )  # fmt: skip
    else:
        insert_media_item(
            conn, id="81", title="Season 1", show_title="Salt Road",
            media_type="tv_season", season_number=1,
        )  # fmt: skip
        conn.execute(
            "UPDATE media_items SET tmdb_id = ?, tvdb_id = ? WHERE id = '81'",
            (PLEX_SHOW.tmdb_id, tvdb_id),
        )
    conn.commit()


def _ask_plex_s(conn, title="Salt Road", **kw):
    return _add(conn, kind="tv", tmdb_id=PLEX_SHOW.tmdb_id, title=title, **kw)


@pytest.mark.parametrize(
    ("picks", "via", "removed"),
    [
        (None, "web", False),
        (SeasonPicks(monitored_seasons=[2], search_seasons=[2]), "web", True),
        (None, "mcp", True),
    ],
    ids=["from the show page", "a season downloaded again", "without the page"],
)
def test_a_show_plex_files_under_another_number_is_asked_of_the_series_the_engine_holds(
    conn, users, fake, picks, via, removed
):
    fake.add_title(SHOW, frozenset({1}))
    _plex_files_it_as_777(conn, fake, removed=removed)

    result = _ask_plex_s(conn, seasons=picks, via=via)

    assert result.ok
    assert set(fake.states([SHOW, PLEX_SHOW])) == {SHOW}
    assert 2 in _wanted(fake)
    for table in ("user_download_requests", "download_notifications"):
        noted = {r["tmdb_id"] for r in conn.execute(f"SELECT tmdb_id FROM {table}")}
        assert noted == {SHOW.tmdb_id}, table


@pytest.mark.parametrize(
    "held", [False, True], ids=["the engine holds no such show", "it holds one it is a part of"]
)
def test_a_show_nothing_ties_to_a_held_series_is_added_under_its_own_number(
    conn, users, fake, held
):
    name = "Salt Road: The Crossing" if held else "Salt Road"
    fake.know_show(PLEX_SHOW.tmdb_id, name, tvdb_id=9701, seasons={1: [PAST]})
    if held:
        fake.add_title(SHOW, frozenset({1}))
        # An earlier ask of the part: it shares its TVDB id with the whole.
        remember_tvdb_id(conn, tmdb_id=PLEX_SHOW.tmdb_id, tvdb_id=9701)
        conn.commit()

    assert _ask_plex_s(conn, title=name).started
    assert PLEX_SHOW in fake.states([PLEX_SHOW])


def _noted(conn) -> set[int]:
    """The shows anybody is noted as waiting for."""
    return {
        row[0]
        for sql in (
            "SELECT tmdb_id FROM user_download_requests",
            "SELECT tmdb_id FROM download_notifications WHERE title != ''",
            "SELECT tmdb_id FROM asks",
        )
        for row in conn.execute(sql)
    }


@pytest.mark.parametrize("picks", [None, SeasonPicks(search_seasons=[2, 3])], ids=["whole", "two"])
def test_a_show_only_tmdb_can_tell_is_held_is_asked_of_the_one_held(conn, users, fake, picks):
    fake.add_title(SHOW, frozenset({1}))
    fake.know_show(
        PLEX_SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST], 3: [PAST]}
    )
    _deleted_by_hand(conn, 2)

    result = _ask_plex_s(conn, user="guest", seasons=picks)

    assert result.ok and result.started
    assert "eason 2" in result.message and "deleted by an admin" in result.message
    assert set(fake.states([SHOW, PLEX_SHOW])) == {SHOW}
    assert _wanted(fake) == {1, 3}
    assert _noted(conn) == {SHOW.tmdb_id}


def test_a_press_begun_again_under_the_listing_held_counts_once(conn, users, fake, monkeypatch):
    fake.add_title(SHOW, frozenset({1}))
    fake.know_show(PLEX_SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST]})
    monkeypatch.setattr(svc, "DOWNLOAD_ADMIN_LIMITER", RateLimiter(1, 60))

    assert _ask_plex_s(conn).ok


def test_a_show_known_from_an_earlier_ask_is_found_without_asking_tmdb(
    conn, users, fake, monkeypatch
):
    fake.add_title(SHOW, frozenset({1}))
    remember_tvdb_id(conn, tmdb_id=PLEX_SHOW.tmdb_id, tvdb_id=9701)
    conn.commit()

    # The source does not know the other number, so an add under it would be refused.
    assert _ask_plex_s(conn).ok
    assert _wanted(fake) == {1, 2, 3}


@pytest.mark.parametrize("username", ["guest", None], ids=["an account", "an address alone"])
@pytest.mark.parametrize("seasons", ["null", "[2, 3]"], ids=["whole", "two"])
def test_an_ask_a_restart_cut_short_goes_to_the_listing_that_is_held(
    conn, users, fake, username, seasons
):
    fake.add_title(SHOW, frozenset({1}))
    fake.know_show(
        PLEX_SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST], 3: [PAST]}
    )
    _deleted_by_hand(conn, 2)
    email = "someone@example.com"
    with conn:
        record_download_notification(
            conn, email=email, title="Salt Road", media_type="tv", service="sonarr",
            tmdb_id=PLEX_SHOW.tmdb_id, username=username,
        )  # fmt: skip
        svc.mark_unread_ask(conn, "tv", PLEX_SHOW.tmdb_id, email, username, seasons)
    if username:
        svc.requested.record(conn, username, "tv", PLEX_SHOW.tmdb_id, NOW)

    svc.finish_unread_asks(conn, fake)

    assert set(fake.states([SHOW, PLEX_SHOW])) == {SHOW}
    assert _wanted(fake) == {1, 3}
    assert _noted(conn) == {SHOW.tmdb_id}
    mails = "SELECT username, unread_ask FROM download_notifications WHERE notified = 0"
    assert [tuple(row) for row in conn.execute(mails)] == [(username, None)]
    nobody = "SELECT detail FROM audit_log WHERE detail LIKE '% by ' OR detail LIKE '% by ;%'"
    assert conn.execute(nobody).fetchall() == []


def _cut_short_under_plex_s(conn, seasons: str, tvdb_id: int | None = None) -> None:
    """The note a restart left of guest's ask under the other listing."""
    with conn:
        record_download_notification(
            conn, email="", title="Salt Road", media_type="tv", service="sonarr",
            tmdb_id=PLEX_SHOW.tmdb_id, tvdb_id=tvdb_id, username="guest",
            season_number=2 if seasons == "[2]" else None,
        )  # fmt: skip
        svc.mark_unread_ask(conn, "tv", PLEX_SHOW.tmdb_id, "", "guest", seasons)


def _waiting_notes(conn) -> list[tuple[int, str | None]]:
    sql = "SELECT tmdb_id, unread_ask FROM download_notifications WHERE notified = 0"
    return [tuple(row) for row in conn.execute(sql)]


@pytest.mark.parametrize("seasons", ["null", "[2]"], ids=["whole", "one"])
def test_a_cut_short_ask_noted_with_the_tvdb_id_still_ends_with_a_note(conn, users, fake, seasons):
    fake.add_title(SHOW, frozenset({1}))
    fake.know_show(PLEX_SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST]})
    _cut_short_under_plex_s(conn, seasons, tvdb_id=9701)

    svc.finish_unread_asks(conn, fake)

    assert _waiting_notes(conn) == [(SHOW.tmdb_id, None)]


def test_a_cut_short_ask_of_which_every_season_is_refused_keeps_waiting(
    conn, users, fake, monkeypatch
):
    mailer = MagicMock()
    monkeypatch.setattr("mediaman.domain.mail.provider.load_mailer", lambda _conn, _key: mailer)
    conn.execute("UPDATE admin_users SET email = 'guest@example.com' WHERE username = 'guest'")
    fake.add_title(SHOW, frozenset({1}))
    fake.know_show(PLEX_SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST]})
    _deleted_by_hand(conn, 2)
    _cut_short_under_plex_s(conn, "[2]")

    svc.finish_unread_asks(conn, fake)
    asked = conn.execute("SELECT created_at FROM download_notifications").fetchone()[0]
    send_request_updates(conn, _KEY, [], now=datetime.fromisoformat(asked).timestamp() + 3601)

    assert mailer.send.call_args_list == []
    assert _waiting_notes(conn) == [(PLEX_SHOW.tmdb_id, "[2]")]


def test_a_cut_short_ask_the_engine_cannot_take_yet_waits_for_the_next_round(
    conn, users, fake, monkeypatch
):
    fake.add_title(SHOW, frozenset({1}))
    fake.know_show(PLEX_SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST]})
    with conn:
        record_download_notification(
            conn, email="", title="Salt Road", media_type="tv", service="sonarr",
            tmdb_id=PLEX_SHOW.tmdb_id, username="guest",
        )  # fmt: skip
        svc.mark_unread_ask(conn, "tv", PLEX_SHOW.tmdb_id, "", "guest", "[2]")
    add = fake.add_title

    def busy(key, *args, **kw):
        if key == SHOW:
            raise EngineUnavailable("no answer")
        return add(key, *args, **kw)

    with monkeypatch.context() as patched:
        patched.setattr(fake, "add_title", busy)
        svc.finish_unread_asks(conn, fake)
    assert _wanted(fake) == {1}

    svc.finish_unread_asks(conn, fake)
    assert _wanted(fake) == {1, 2}


def test_a_fresh_copy_of_a_season_goes_to_the_listing_of_its_show_that_is_held(
    conn, users, fake, monkeypatch
):
    mailer = MagicMock()
    monkeypatch.setattr("mediaman.domain.mail.provider.load_mailer", lambda _conn, _key: mailer)
    conn.execute("UPDATE admin_users SET email = 'boss@example.com' WHERE username = 'boss'")
    fake.add_title(SHOW, frozenset({1}))
    fake.know_show(PLEX_SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST]})
    audit_id = log_audit(conn, "80", "deleted", "for:Salt Road")
    # Plex had it under a TVDB id TMDB does not give.
    record_deleted_media(
        conn, audit_id, media_type="tv_season", tmdb_id=PLEX_SHOW.tmdb_id, tvdb_id=9799,
        season_number=2, title="Salt Road",
    )  # fmt: skip
    conn.commit()

    assert _again(conn, tvdb_id=9799, season_number=2).ok
    assert _wanted(fake) == {1, 2}
    asked_for = conn.execute("SELECT tmdb_id FROM user_download_requests").fetchall()
    assert [row[0] for row in asked_for] == [SHOW.tmdb_id]
    _arrive(fake, SHOW, EpisodeRef(2, 1))
    _sync(conn)
    assert [c.kwargs["to"] for c in mailer.send.call_args_list] == ["boss@example.com"]


@pytest.mark.parametrize(
    "matches",
    [
        [(SHOW.tmdb_id, 9701), (PLEX_SHOW.tmdb_id, None)],
        [(PLEX_SHOW.tmdb_id, None), (None, 9701)],
    ],
    ids=["matched afresh with no TVDB id", "matched afresh with no TMDB id"],
)
def test_numbers_of_two_plex_matches_never_send_an_ask_to_another_show(conn, users, fake, matches):
    fake.add_title(SHOW, frozenset({1}))
    fake.know_show(PLEX_SHOW.tmdb_id, "Tin Harbour", tvdb_id=9702, seasons={1: [PAST], 2: [PAST]})
    for tmdb_id, tvdb_id in matches:
        item = {"plex_rating_key": "81", "title": "Season 1", "season_number": 1}
        item |= {"tmdb_id": tmdb_id, "tvdb_id": tvdb_id}
        upsert_media_item(
            conn, item=item, library_id="1", media_type="tv_season", import_date=None
        )  # fmt: skip
    conn.commit()

    result = _ask_plex_s(conn, seasons=SeasonPicks(monitored_seasons=[2], search_seasons=[2]))

    assert result.ok
    assert 2 in {s.number for s in fake.states([PLEX_SHOW])[PLEX_SHOW].seasons if s.wanted}
    assert 2 not in _wanted(fake)
    for table in ("user_download_requests", "download_notifications"):
        noted = {r["tmdb_id"] for r in conn.execute(f"SELECT tmdb_id FROM {table}")}
        assert noted == {PLEX_SHOW.tmdb_id}, table


def test_a_show_is_not_added_while_the_engine_cannot_say_whether_it_holds_it(
    conn, users, fake, monkeypatch
):
    fake.add_title(SHOW, frozenset({1}))
    _plex_files_it_as_777(conn, fake)

    answered = fake.title_for

    def missed_once(kind, **ids):
        monkeypatch.setattr(fake, "title_for", answered)
        raise EngineUnavailable("no answer")

    monkeypatch.setattr(fake, "title_for", missed_once)

    result = _ask_plex_s(conn, user="guest")

    assert (result.ok, result.status, result.reason) == (False, 503, "unanswered")
    assert set(fake.states([SHOW, PLEX_SHOW])) == {SHOW}
    assert conn.execute("SELECT COUNT(*) FROM user_download_requests").fetchone()[0] == 0
    assert _ask_plex_s(conn, user="guest").ok
    assert set(fake.states([SHOW, PLEX_SHOW])) == {SHOW}
