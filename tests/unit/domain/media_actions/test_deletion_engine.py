"""An admin's delete while the download engine is on: the engine forgets the title, mediaman
removes its files under the deletion guards, and no Radarr or Sonarr is asked."""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime
from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain import arr_or_engine
from mediaman.domain.engine.api import (
    EngineError,
    EpisodeRef,
    MediaFile,
    QueueStatus,
    Release,
    TitleKey,
)
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.media_actions import deletion
from mediaman.domain.media_actions.deletion import DeletePlan, DeleteRefused, delete_confirm
from mediaman.platform.storage import deletion as storage_deletion
from tests.helpers.factories import insert_media_item

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
FILM = TitleKey("movie", 603)
SHOW = TitleKey("tv", 701)


class _Boom:
    def __getattr__(self, name: str):
        raise AssertionError(f"the engine was asked for {name}")


class _Shared(FakeEngine):
    """An engine with one more file of the show, holding episode 3 of season 1 and the first of
    season 2, kept as the live engine keeps it while either season still holds it."""

    shared = ""

    def files_of(self, key: TitleKey, season: int | None = None) -> tuple[MediaFile, ...]:
        mine = super().files_of(key, season)
        if key != SHOW or not self.shared:
            return mine
        seasons = {1, 2} if season is None else {season}
        eps = tuple(e for e in (EpisodeRef(1, 3), EpisodeRef(2, 1)) if e.season in seasons)
        return (*mine, MediaFile(self.shared, 100, "1080p", NOW, eps))

    def imported_at(self):
        return {**super().imported_at(), **({self.shared: NOW} if self.shared else {})}


class _Strict(FakeEngine):
    """An engine that refuses to evict while the caller holds a transaction open, as the live
    engine does: it writes on the caller thread's own connection."""

    conn = None

    def forget_files(self, key: TitleKey, season: int | None = None) -> tuple[MediaFile, ...]:
        assert self.conn is not None and not self.conn.in_transaction
        return super().forget_files(key, season)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    for limiter in (
        deletion._DELETE_LIMITER,
        deletion._DELETES_WITHOUT_PASSWORD,
        deletion._USER_DELETES_WITHOUT_PASSWORD,
    ):
        limiter.reset()
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    monkeypatch.setattr(arr_or_engine, "_published", [None])
    nothing = PlayingNow(frozenset(), frozenset(), True)
    with patch.object(deletion, "playing_now", return_value=nothing):
        yield


@pytest.fixture
def root(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "keep.txt").write_text("x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(lib))
    return lib


@pytest.fixture
def no_arr():
    boom = AssertionError("an arr client was built")
    with (
        patch.object(deletion, "build_radarr_from_db", side_effect=boom),
        patch.object(deletion, "build_sonarr_from_db", side_effect=boom),
    ):
        yield


def _engine(root, cls=FakeEngine, movies=None):
    return cls(
        now=NOW,
        roots={
            "movie": str(movies or root / "movies"),
            "tv": str(root / "tv"),
            "anime": str(root / "anime"),
        },
    )


def _unlink_refused(monkeypatch, paths) -> None:
    """The unlink of each of *paths* is refused, as in a folder mediaman may not write."""
    real = storage_deletion._unlink_regular_file

    def unlink(path, roots):
        if str(path) in paths:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, roots)

    monkeypatch.setattr(storage_deletion, "_unlink_regular_file", unlink)


def _switch_on(monkeypatch, engine):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(arr_or_engine, "_published", [engine])


def _fetch(engine, release) -> list[str]:
    """Download *release* into the engine's library and put its files on disk."""
    engine.add_title(release.key)
    engine.offer(release)
    engine.run_searches()
    engine.finish(next(q.ref for q in engine.queue() if q.status is not QueueStatus.SEARCHING))
    paths = [f.path for f in engine.files_of(release.key)]
    for path in paths:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(b"x" * 100)
    return paths


def _film(engine) -> list[str]:
    engine.know_movie(FILM.tmdb_id, "Glass Harbour", year=2020)
    return _fetch(engine, Release(FILM, "g1", 1, "Indexer One", "Glass.Harbour", "1080p", 100, 3))


def _season(engine) -> list[str]:
    aired = date(2025, 1, 1)
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [aired, aired]})
    pack = (EpisodeRef(1, 1), EpisodeRef(1, 2))
    return _fetch(
        engine,
        Release(SHOW, "g2", 1, "Indexer One", "Salt.Road.S01", "1080p", 200, 3, episodes=pack),
    )


def _item(conn, media_id, paths, *, season=None):
    insert_media_item(
        conn,
        id=media_id,
        title="Glass Harbour" if season is None else "Salt Road",
        media_type="movie" if season is None else "season",
        season_number=season,
        plex_rating_key=media_id,
        show_rating_key=None if season is None else "show",
        file_path=paths[0],
        file_size_bytes=100 * len(paths),
        radarr_id=11 if season is None else None,
        sonarr_id=None if season is None else 12,
    )
    conn.execute(
        "UPDATE media_items SET tracked_files = ?, tmdb_id = ?, tvdb_id = ? WHERE id = ?",
        (
            json.dumps([{"path": p, "size": 100} for p in paths]),
            FILM.tmdb_id if season is None else SHOW.tmdb_id,
            None if season is None else 9701,
            media_id,
        ),
    )
    conn.commit()


def _delete(conn, media_id):
    return delete_confirm(
        conn,
        DeletePlan(ids=(media_id,), digest=None),
        user="admin",
        role="admin",
        via="test",
        reauthed=True,
        even_if_playing=False,
        secret_key="test-secret",
    )


def _exists(conn, media_id) -> bool:
    return (
        conn.execute("SELECT 1 FROM media_items WHERE id = ?", (media_id,)).fetchone() is not None
    )


def _intent(conn):
    row = conn.execute(
        "SELECT target_kind, target_id, last_error, confirmed_at FROM delete_intents"
        " ORDER BY id DESC"
    ).fetchone()
    return None if row is None else tuple(row)


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_off_and_shadow_delete_through_radarr_and_never_ask_the_engine(
    conn, root, monkeypatch, mode
):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    _item(conn, "m1", ["/media/movies/Glass Harbour (2020)/Glass Harbour.mkv"])
    radarr = MagicMock()
    radarr.get_movie_by_id.return_value = {
        "id": 11,
        "tmdbId": FILM.tmdb_id,
        "path": "/movies/Glass Harbour (2020)",
        "hasFile": True,
        "movieFile": {"relativePath": "Glass Harbour.mkv", "size": 100},
    }

    with patch.object(deletion, "build_radarr_from_db", return_value=radarr):
        _delete(conn, "m1")

    radarr.delete_movie.assert_called_once_with(11)
    assert not _exists(conn, "m1")


def test_while_the_engine_starts_a_delete_says_so_and_changes_nothing(
    conn, root, monkeypatch, no_arr
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    film = root / "Glass Harbour.mkv"
    film.write_bytes(b"x" * 100)
    _item(conn, "m1", [str(film)])

    with pytest.raises(DeleteRefused) as refused:
        _delete(conn, "m1")

    assert (refused.value.status, refused.value.message) == (503, arr_or_engine.STARTING)
    assert film.exists()
    assert _exists(conn, "m1")


def test_a_film_is_forgotten_by_the_engine_and_its_files_removed(conn, root, monkeypatch, no_arr):
    engine = _engine(root, _Strict)
    engine.conn = conn
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", paths)

    result = _delete(conn, "m1")

    assert result.ids == ["m1"]
    assert "Radarr" not in result.message
    assert not any(os.path.exists(p) for p in paths)
    assert engine.states([FILM])[FILM].evicted
    assert not _exists(conn, "m1")
    kind, target, error, confirmed = _intent(conn)
    assert (kind, target, error) == ("engine", f"movie:{FILM.tmdb_id}:", None)
    assert confirmed is not None
    # Still marked for Radarr/Sonarr, should the engine be switched off again.
    assert conn.execute("SELECT radarr_id FROM pending_unmonitors").fetchone()[0] == 11


def test_a_seasons_files_the_engine_gives_back_go_even_where_plex_lists_fewer(
    conn, root, monkeypatch, no_arr
):
    engine = _engine(root)
    first, second = _season(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "s1", [first], season=1)

    _delete(conn, "s1")

    assert not os.path.exists(first)
    assert not os.path.exists(second)
    assert _intent(conn)[1] == f"tv:{SHOW.tmdb_id}:1"


def test_with_no_delete_folders_nothing_is_forgotten_or_removed(conn, root, monkeypatch, no_arr):
    engine = _engine(root)
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", paths)
    monkeypatch.delenv("MEDIAMAN_DELETE_ROOTS")

    with pytest.raises(DeleteRefused):
        _delete(conn, "m1")

    assert all(os.path.exists(p) for p in paths)
    assert not engine.states([FILM])[FILM].evicted
    assert _intent(conn) is None


def test_an_item_whose_files_are_not_recorded_yet_is_not_deleted(conn, root, monkeypatch, no_arr):
    engine = _engine(root)
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", paths)
    conn.execute("UPDATE media_items SET tracked_files = NULL")
    conn.commit()

    with pytest.raises(DeleteRefused):
        _delete(conn, "m1")

    assert all(os.path.exists(p) for p in paths)
    assert not engine.states([FILM])[FILM].evicted
    assert _exists(conn, "m1")


def test_a_file_outside_the_delete_folders_refuses_before_anything_is_forgotten(
    conn, root, tmp_path, monkeypatch, no_arr
):
    engine = _engine(root, movies=tmp_path / "elsewhere")
    outside = _film(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", outside)

    with pytest.raises(DeleteRefused) as refused:
        _delete(conn, "m1")

    assert "not inside a delete folder" in (refused.value.message or "")
    assert all(os.path.exists(p) for p in outside)
    assert not engine.states([FILM])[FILM].evicted


def test_a_file_holding_an_episode_of_another_season_stays_and_the_season_is_deleted(
    conn, root, monkeypatch, no_arr
):
    engine = _engine(root, _Shared)
    first, second = _season(engine)
    shared = os.path.join(os.path.dirname(first), "Salt.Road.S01E03-S02E01.mkv")
    with open(shared, "wb") as fh:
        fh.write(b"x" * 100)
    engine.shared = shared
    _switch_on(monkeypatch, engine)
    _item(conn, "s1", [first, second, shared], season=1)

    result = _delete(conn, "s1")

    assert result.ids == ["s1"]
    assert "another season" in result.message
    assert not os.path.exists(first)
    assert not os.path.exists(second)
    assert os.path.exists(shared)
    assert not _exists(conn, "s1")


def test_a_failed_unlink_leaves_the_title_to_the_engine_and_a_second_press_finishes_it(
    conn, root, monkeypatch, no_arr
):
    engine = _engine(root)
    first, second = _season(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "s1", [first], season=1)
    with monkeypatch.context() as refusing:
        _unlink_refused(refusing, {first, second})
        with pytest.raises(DeleteRefused):
            _delete(conn, "s1")
        assert os.path.exists(first)
        assert not engine.states([SHOW])[SHOW].evicted
        assert {f.path for f in engine.files_of(SHOW)} == {first, second}

    _delete(conn, "s1")

    assert not os.path.exists(first)
    assert not os.path.exists(second)
    assert engine.states([SHOW])[SHOW].evicted
    assert not _exists(conn, "s1")


class _ForgetFailsOnce(FakeEngine):
    failed = False

    def forget_files(self, key: TitleKey, season: int | None = None) -> tuple[MediaFile, ...]:
        if not self.failed:
            self.failed = True
            raise EngineError("the engine could not write")
        return super().forget_files(key, season)


def test_a_forget_that_fails_after_the_files_went_is_finished_by_a_second_press(
    conn, root, monkeypatch, no_arr
):
    engine = _engine(root, _ForgetFailsOnce)
    paths = _film(engine)
    (root / "movies" / "Another Film.mkv").write_bytes(b"x")
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", paths)

    with pytest.raises(DeleteRefused) as refused:
        _delete(conn, "m1")
    assert refused.value.status == 502
    assert not any(os.path.exists(p) for p in paths)
    assert _exists(conn, "m1")

    _delete(conn, "m1")

    assert engine.states([FILM])[FILM].evicted
    assert not _exists(conn, "m1")


def test_a_forget_that_fails_after_the_files_went_leaves_the_intent_open_for_the_reconcile(
    conn, root, monkeypatch, no_arr
):
    from mediaman.web.repository.delete_intents import (
        build_verify_gone,
        reconcile_pending_delete_intents,
    )

    engine = _engine(root, _ForgetFailsOnce)
    paths = _film(engine)
    (root / "movies" / "Another Film.mkv").write_bytes(b"x")
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", paths)

    with pytest.raises(DeleteRefused):
        _delete(conn, "m1")

    row = conn.execute("SELECT completed_at, last_error FROM delete_intents").fetchone()
    assert tuple(row) == (None, None)
    assert not engine.states([FILM])[FILM].evicted

    resolved = reconcile_pending_delete_intents(
        conn, verify_gone=build_verify_gone(conn, "test-secret"), delete_roots=[str(root)]
    )

    assert resolved == 1
    assert engine.states([FILM])[FILM].evicted
    assert not _exists(conn, "m1")


def test_a_season_whose_every_file_holds_another_seasons_episodes_is_refused(
    conn, root, monkeypatch, no_arr
):
    engine = _engine(root, _Shared)
    first, _ = _season(engine)
    shared = os.path.join(os.path.dirname(first), "Salt.Road.S01E03-S02E01.mkv")
    with open(shared, "wb") as fh:
        fh.write(b"x" * 100)
    engine.shared = shared
    _switch_on(monkeypatch, engine)
    _item(conn, "s1", [shared], season=1)

    with pytest.raises(DeleteRefused) as refused:
        _delete(conn, "s1")

    assert "another season" in (refused.value.message or "")
    assert os.path.exists(shared)
    assert not engine.states([SHOW])[SHOW].evicted
    assert _intent(conn) is None


def test_a_file_in_a_folder_mediaman_cannot_write_is_refused_before_anything_is_forgotten(
    conn, root, monkeypatch, no_arr
):
    engine = _engine(root)
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", paths)
    folder = os.path.dirname(paths[0])
    monkeypatch.setattr(os, "access", lambda path, mode: os.path.normpath(path) != folder)

    with pytest.raises(DeleteRefused) as refused:
        _delete(conn, "m1")

    assert "cannot remove files" in (refused.value.message or "")
    assert all(os.path.exists(p) for p in paths)
    assert not engine.states([FILM])[FILM].evicted
    assert _intent(conn) is None


def test_another_folders_copy_found_by_its_id_alone_is_neither_removed_nor_forgotten(
    conn, root, monkeypatch, no_arr
):
    engine = _engine(root)
    theirs = _film(engine)
    _switch_on(monkeypatch, engine)
    plex = root / "Other Copies" / "Glass Harbour.mkv"
    plex.parent.mkdir()
    plex.write_bytes(b"x" * 100)
    _item(conn, "m1", [str(plex)])

    _delete(conn, "m1")

    assert not plex.exists()
    assert all(os.path.exists(p) for p in theirs)
    assert not engine.states([FILM])[FILM].evicted
    assert not _exists(conn, "m1")


def test_a_symlink_is_never_removed_nor_its_title_forgotten(conn, root, monkeypatch, no_arr):
    engine = _engine(root)
    _film(engine)
    _switch_on(monkeypatch, engine)
    target = root / "Glass Harbour.mkv"
    target.write_bytes(b"x" * 100)
    link = root / "linked.mkv"
    link.symlink_to(target)
    _item(conn, "m1", [str(link)])

    with pytest.raises(DeleteRefused):
        _delete(conn, "m1")

    assert link.is_symlink()
    assert target.exists()
    assert not engine.states([FILM])[FILM].evicted
