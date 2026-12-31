"""The deletion pass while the download engine is on: the engine forgets a title's files and
mediaman removes them; while the engine cannot be asked, nothing is deleted."""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, date, datetime

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    EngineError,
    EpisodeRef,
    MediaFile,
    QueueStatus,
    Release,
    TitleKey,
)
from mediaman.domain.library.scanner.deletions import DeletionExecutor
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    schedule_eviction,
)
from mediaman.platform.storage import deletion as storage_deletion
from mediaman.shared.arr_move import applying_an_import
from mediaman.shared.time import now_iso
from tests.helpers.factories import insert_media_item
from tests.helpers.fake_engine import FakeEngine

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

    def _file(self, seasons):
        eps = tuple(e for e in (EpisodeRef(1, 3), EpisodeRef(2, 1)) if e.season in seasons)
        return MediaFile(self.shared, 100, "1080p", NOW, eps)

    def files_of(self, key: TitleKey, season: int | None = None) -> tuple[MediaFile, ...]:
        mine = super().files_of(key, season)
        if key != SHOW or not self.shared:
            return mine
        return (*mine, self._file({1, 2} if season is None else {season}))

    def imported_at(self):
        return {**super().imported_at(), **({self.shared: NOW} if self.shared else {})}


class _Strict(FakeEngine):
    """An engine that refuses to evict while the caller holds a transaction open, as the live
    engine does: it writes on the caller thread's own connection."""

    conn = None

    def forget_files(self, key, season=None, gone=None) -> tuple[MediaFile, ...]:
        assert self.conn is not None and not self.conn.in_transaction
        return super().forget_files(key, season, gone)


@pytest.fixture(autouse=True)
def _seam(monkeypatch):
    monkeypatch.setattr(current, "_published", [None])


@pytest.fixture
def root(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "keep.txt").write_text("x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(lib))
    return lib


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
    monkeypatch.setattr(current, "_published", [engine])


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


def _row(conn, media_id, paths, *, season=None, tmdb_id=FILM.tmdb_id, tvdb_id=None):
    insert_media_item(
        conn,
        id=media_id,
        title=media_id,
        media_type="movie" if season is None else "season",
        season_number=season,
        plex_rating_key=media_id,
        file_path=paths[0],
        file_size_bytes=100 * len(paths),
    )
    conn.execute(
        "UPDATE media_items SET tracked_files = ?, tmdb_id = ?, tvdb_id = ? WHERE id = ?",
        (json.dumps([{"path": p, "size": 100} for p in paths]), tmdb_id, tvdb_id, media_id),
    )
    conn.execute(
        "INSERT OR IGNORE INTO settings (key, value, updated_at) "
        "VALUES ('plex_libraries', '[\"1\"]', '2026-01-01')"
    )
    conn.commit()
    action_id = schedule_eviction(conn, media_id, "for:Lantern Bay", now_iso())
    conn.commit()
    return action_id


def _run(conn, action_id):
    return DeletionExecutor(conn=conn).execute(only={action_id})


def _evicted(conn) -> list[str]:
    rows = conn.execute("SELECT media_item_id FROM audit_log WHERE action = 'evicted'")
    return [r[0] for r in rows]


def _audits(conn, action) -> list[str]:
    rows = conn.execute("SELECT detail FROM audit_log WHERE action = ? ORDER BY id", (action,))
    return [r[0] for r in rows]


@pytest.mark.parametrize("mode", ["on", "off"])
def test_while_the_engine_cannot_be_asked_nothing_is_deleted_and_the_row_waits(
    conn, root, monkeypatch, mode
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    if mode != "on":
        monkeypatch.setattr(current, "_published", [_Boom()])
    film = root / "Quiet Field.mkv"
    film.write_bytes(b"x" * 100)
    action_id = _row(conn, "film", [str(film)])

    assert _run(conn, action_id) == {"deleted": 0, "reclaimed_bytes": 0}

    assert film.exists()
    status = "SELECT delete_status FROM scheduled_actions WHERE id = ?"
    assert conn.execute(status, (action_id,)).fetchone()[0] == "pending"


def test_nothing_is_deleted_while_an_import_is_applied_and_it_is_once_that_is_done(
    conn, root, monkeypatch
):
    engine = _engine(root)
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    action_id = _row(conn, "film", paths)

    with applying_an_import():
        assert _run(conn, action_id) == {"deleted": 0, "reclaimed_bytes": 0}
        assert all(os.path.exists(p) for p in paths)

    assert _run(conn, action_id)["deleted"] == 1


def test_an_evicted_film_is_forgotten_by_the_engine_then_removed_by_mediaman(
    conn, root, monkeypatch
):
    engine = _engine(root, _Strict)
    engine.conn = conn
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    action_id = _row(conn, "film", paths)

    result = _run(conn, action_id)

    assert result == {"deleted": 1, "reclaimed_bytes": 100}
    assert not any(os.path.exists(p) for p in paths)
    assert engine.files_of(FILM) == ()
    assert engine.states([FILM])[FILM].evicted
    assert _evicted(conn) == ["film"]


def test_files_the_engine_gives_back_that_plex_does_not_list_go_too(conn, root, monkeypatch):
    engine = _engine(root)
    first, second = _season(engine)
    _switch_on(monkeypatch, engine)
    action_id = _row(conn, "s1", [first], season=1, tmdb_id=SHOW.tmdb_id, tvdb_id=9701)

    result = _run(conn, action_id)

    assert result["deleted"] == 1
    assert not os.path.exists(first)
    assert not os.path.exists(second)


def test_a_file_outside_the_delete_folders_stops_the_removal_before_anything_is_forgotten(
    conn, root, tmp_path, monkeypatch
):
    engine = _engine(root, movies=tmp_path / "elsewhere")
    outside = _film(engine)
    _switch_on(monkeypatch, engine)
    action_id = _row(conn, "film", outside)

    assert _run(conn, action_id)["deleted"] == 0

    assert all(os.path.exists(p) for p in outside)
    assert [f.path for f in engine.files_of(FILM)] == outside
    assert any("not inside a delete folder" in d for d in _audits(conn, "delete_refused"))


def test_a_symlink_is_never_removed_nor_its_title_forgotten(conn, root, monkeypatch):
    engine = _engine(root)
    _film(engine)
    _switch_on(monkeypatch, engine)
    target = root / "Glass Harbour.mkv"
    target.write_bytes(b"x" * 100)
    link = root / "linked.mkv"
    link.symlink_to(target)
    action_id = _row(conn, "film", [str(link)])

    assert _run(conn, action_id)["deleted"] == 0

    assert link.is_symlink()
    assert target.exists()
    assert engine.files_of(FILM) != ()
    assert any("symlink" in d for d in _audits(conn, "delete_refused"))


def test_a_file_holding_an_episode_of_another_season_stays_and_the_season_is_still_deleted(
    conn, root, monkeypatch
):
    engine = _engine(root, _Shared)
    first, second = _season(engine)
    shared = os.path.join(os.path.dirname(first), "Salt.Road.S01E03-S02E01.mkv")
    with open(shared, "wb") as fh:
        fh.write(b"x" * 100)
    engine.shared = shared
    _switch_on(monkeypatch, engine)
    action_id = _row(
        conn, "s1", [first, second, shared], season=1, tmdb_id=SHOW.tmdb_id, tvdb_id=9701
    )

    assert _run(conn, action_id) == {"deleted": 1, "reclaimed_bytes": 200}

    assert not os.path.exists(first)
    assert not os.path.exists(second)
    assert os.path.exists(shared)
    assert _evicted(conn) == ["s1"]


def test_a_season_beside_one_that_stays_logs_no_shared_file_when_none_holds_both(
    conn, root, monkeypatch, caplog
):
    engine = _engine(root)
    aired = date(2025, 1, 1)
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [aired], 2: [aired]})
    engine.add_title(SHOW)
    for n in (1, 2):
        engine.offer(
            Release(
                SHOW,
                f"g{n}",
                1,
                "Indexer One",
                f"Salt.Road.S0{n}",
                "1080p",
                100,
                3,
                episodes=(EpisodeRef(n, 1),),
            )
        )
    engine.run_searches()
    for ref in [q.ref for q in engine.queue() if q.status is not QueueStatus.SEARCHING]:
        engine.finish(ref)
    first, second = (engine.files_of(SHOW, n)[0].path for n in (1, 2))
    for path in (first, second):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(b"x" * 100)
    _switch_on(monkeypatch, engine)
    action_id = _row(conn, "s1", [first], season=1, tmdb_id=SHOW.tmdb_id, tvdb_id=9701)

    with caplog.at_level(logging.INFO):
        assert _run(conn, action_id) == {"deleted": 1, "reclaimed_bytes": 100}

    assert os.path.exists(second)
    assert "shared_kept" not in caplog.text


def test_a_failed_unlink_leaves_the_title_to_the_engine_and_a_later_pass_finishes_it(
    conn, root, monkeypatch
):
    engine = _engine(root)
    first, second = _season(engine)
    _switch_on(monkeypatch, engine)
    action_id = _row(conn, "s1", [first], season=1, tmdb_id=SHOW.tmdb_id, tvdb_id=9701)
    with monkeypatch.context() as refusing:
        _unlink_refused(refusing, {first, second})
        assert _run(conn, action_id) == {"deleted": 0, "reclaimed_bytes": 0}
        assert os.path.exists(first)
        assert not engine.states([SHOW])[SHOW].evicted
        assert {f.path for f in engine.files_of(SHOW)} == {first, second}

    assert _run(conn, action_id)["deleted"] == 1

    assert not os.path.exists(first)
    assert not os.path.exists(second)
    assert engine.states([SHOW])[SHOW].evicted


class _Crash(Exception):
    pass


class _DiesOnce(FakeEngine):
    """An engine whose first forget never returns, as when the process dies just before it."""

    died = False

    def forget_files(self, key, season=None, gone=None) -> tuple[MediaFile, ...]:
        if not self.died:
            self.died = True
            raise _Crash
        return super().forget_files(key, season, gone)


def test_a_removal_cut_short_before_the_engine_forgot_has_it_forgotten_when_recovered(
    conn, root, monkeypatch
):
    engine = _engine(root, _DiesOnce)
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    action_id = _row(conn, "film", paths)
    with pytest.raises(_Crash):
        _run(conn, action_id)
    assert not any(os.path.exists(p) for p in paths)
    assert not engine.states([FILM])[FILM].evicted

    _run(conn, action_id)

    assert engine.states([FILM])[FILM].evicted
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0


class _ForgetFailsOnce(FakeEngine):
    failed = False

    def forget_files(self, key, season=None, gone=None) -> tuple[MediaFile, ...]:
        if not self.failed:
            self.failed = True
            raise EngineError("the engine could not write")
        return super().forget_files(key, season, gone)


def test_a_forget_that_fails_after_the_files_went_is_finished_by_the_next_pass(
    conn, root, monkeypatch
):
    engine = _engine(root, _ForgetFailsOnce)
    paths = _film(engine)
    (root / "movies" / "Another Film.mkv").write_bytes(b"x")
    _switch_on(monkeypatch, engine)
    action_id = _row(conn, "film", paths)

    assert _run(conn, action_id)["deleted"] == 0
    assert not any(os.path.exists(p) for p in paths)
    assert not engine.states([FILM])[FILM].evicted

    assert _run(conn, action_id)["deleted"] == 1

    assert engine.states([FILM])[FILM].evicted
    assert _evicted(conn) == ["film"]


def test_a_season_whose_every_file_holds_another_seasons_episodes_is_refused(
    conn, root, monkeypatch
):
    engine = _engine(root, _Shared)
    first, _ = _season(engine)
    shared = os.path.join(os.path.dirname(first), "Salt.Road.S01E03-S02E01.mkv")
    with open(shared, "wb") as fh:
        fh.write(b"x" * 100)
    engine.shared = shared
    _switch_on(monkeypatch, engine)
    action_id = _row(conn, "s1", [shared], season=1, tmdb_id=SHOW.tmdb_id, tvdb_id=9701)

    assert _run(conn, action_id) == {"deleted": 0, "reclaimed_bytes": 0}

    assert os.path.exists(shared)
    assert not engine.states([SHOW])[SHOW].evicted
    assert any("another season" in d for d in _audits(conn, "delete_refused"))


def test_a_file_in_a_folder_mediaman_cannot_write_is_refused_before_anything_is_forgotten(
    conn, root, monkeypatch
):
    engine = _engine(root)
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    action_id = _row(conn, "film", paths)
    folder = os.path.dirname(paths[0])
    monkeypatch.setattr(os, "access", lambda path, mode: os.path.normpath(path) != folder)

    assert _run(conn, action_id)["deleted"] == 0

    assert all(os.path.exists(p) for p in paths)
    assert not engine.states([FILM])[FILM].evicted
    assert any("cannot remove files" in d for d in _audits(conn, "delete_refused"))


def test_another_folders_copy_found_by_its_id_alone_is_neither_removed_nor_forgotten(
    conn, root, monkeypatch
):
    engine = _engine(root)
    theirs = _film(engine)
    _switch_on(monkeypatch, engine)
    plex = root / "Other Copies" / "Glass Harbour.mkv"
    plex.parent.mkdir()
    plex.write_bytes(b"x" * 100)
    action_id = _row(conn, "film", [str(plex)])

    assert _run(conn, action_id) == {"deleted": 1, "reclaimed_bytes": 100}

    assert not plex.exists()
    assert all(os.path.exists(p) for p in theirs)
    assert [f.path for f in engine.files_of(FILM)] == theirs
    assert not engine.states([FILM])[FILM].evicted


def test_a_file_another_item_tracks_is_not_removed_with_the_files_given_back(
    conn, root, monkeypatch
):
    engine = _engine(root)
    first, second = _season(engine)
    _switch_on(monkeypatch, engine)
    insert_media_item(conn, id="other", title="other", plex_rating_key="other", file_path=second)
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = 'other'",
        (json.dumps([{"path": second, "size": 100}]),),
    )
    action_id = _row(conn, "s1", [first], season=1, tmdb_id=SHOW.tmdb_id, tvdb_id=9701)

    _run(conn, action_id)

    assert not os.path.exists(first)
    assert os.path.exists(second)


def test_a_season_with_a_file_another_item_tracks_is_forgotten_and_done_without_that_file(
    conn, root, monkeypatch
):
    engine = _engine(root)
    first, second = _season(engine)
    _switch_on(monkeypatch, engine)
    insert_media_item(conn, id="other", title="other", plex_rating_key="other", file_path=second)
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = 'other'",
        (json.dumps([{"path": second, "size": 100}]),),
    )
    action_id = _row(conn, "s1", [first, second], season=1, tmdb_id=SHOW.tmdb_id, tvdb_id=9701)

    assert _run(conn, action_id)["deleted"] == 1

    assert not os.path.exists(first)
    assert os.path.exists(second)
    assert engine.states([SHOW])[SHOW].evicted
    assert _evicted(conn) == ["s1"]


def test_a_season_row_with_no_season_number_waits_rather_than_evicting_the_whole_show(
    conn, root, monkeypatch
):
    engine = _engine(root)
    paths = _season(engine)
    _switch_on(monkeypatch, engine)
    action_id = _row(conn, "s", paths, season=1, tmdb_id=SHOW.tmdb_id, tvdb_id=9701)
    conn.execute("UPDATE media_items SET season_number = NULL WHERE id = 's'")
    conn.commit()

    assert _run(conn, action_id)["deleted"] == 0

    assert all(os.path.exists(p) for p in paths)
    assert not engine.states([SHOW])[SHOW].evicted


def test_a_folder_where_a_file_should_be_stops_the_removal_before_anything_is_forgotten(
    conn, root, monkeypatch
):
    engine = _engine(root)
    _film(engine)
    _switch_on(monkeypatch, engine)
    odd = root / "Glass Harbour.mkv"
    odd.mkdir()
    action_id = _row(conn, "film", [str(odd)])

    assert _run(conn, action_id)["deleted"] == 0

    assert odd.is_dir()
    assert engine.files_of(FILM) != ()


@pytest.mark.parametrize("kind", ["film", "season"])
def test_a_title_whose_every_file_another_item_tracks_is_refused_and_stays_in_the_engine(
    conn, root, monkeypatch, kind
):
    engine = _engine(root)
    if kind == "film":
        key, paths, season, ids = FILM, _film(engine), None, {}
    else:
        key, paths, season, ids = SHOW, _season(engine), 1, {"tmdb_id": 701, "tvdb_id": 9701}
    _switch_on(monkeypatch, engine)
    # Stored elsewhere: an item at the same path already holds the removal back.
    elsewhere = str(root / "Elsewhere")
    insert_media_item(conn, id="other", title="other", plex_rating_key="other", file_path=elsewhere)
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = 'other'",
        (json.dumps([{"path": p, "size": 100} for p in paths]),),
    )
    action_id = _row(conn, "due", paths, season=season, **ids)

    assert _run(conn, action_id) == {"deleted": 0, "reclaimed_bytes": 0}

    assert all(os.path.exists(p) for p in paths)
    assert not engine.states([key])[key].evicted
    assert [f.path for f in engine.files_of(key)] == paths
    assert _evicted(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM deleted_media").fetchone()[0] == 0
    assert any("another title uses its files" in d for d in _audits(conn, "delete_refused"))


def _status(conn, action_id) -> str:
    sql = "SELECT delete_status FROM scheduled_actions WHERE id = ?"
    return conn.execute(sql, (action_id,)).fetchone()[0]


def test_a_title_being_moved_is_deleted_only_once_the_move_is_done(conn, root, monkeypatch):
    _switch_on(monkeypatch, _engine(root))
    film = root / "Quiet Field.mkv"
    film.write_bytes(b"x" * 100)
    action_id = _row(conn, "film", [str(film)])
    movie = conn.execute(
        "INSERT INTO engine_movies (tmdb_id, title, added_at) VALUES (?, 'Quiet Field', 'x')",
        (FILM.tmdb_id,),
    ).lastrowid
    conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, asked_at,"
        " updated_at) VALUES ('movie', ?, 1, 2, 'room', 'copying', 'x', 'x')",
        (movie,),
    )
    conn.commit()

    assert _run(conn, action_id)["deleted"] == 0
    assert film.exists()
    assert _status(conn, action_id) == "pending"

    conn.execute("UPDATE engine_moves SET state = 'done'")
    conn.commit()

    assert _run(conn, action_id)["deleted"] == 1
    assert not film.exists()


@pytest.mark.parametrize("away", [True, False])
def test_a_title_with_a_file_on_a_disk_that_is_away_loses_nothing(conn, root, monkeypatch, away):
    _switch_on(monkeypatch, _engine(root))
    here = root / "Salt Road" / "Season 1" / "e1.mkv"
    there = root / "garage" / "Salt Road" / "Season 1" / "e2.mkv"
    for file in (here, *(() if away else (there,))):
        file.parent.mkdir(parents=True)
        file.write_bytes(b"x" * 100)
    conn.execute(
        "INSERT INTO engine_root_folders (kind, path, added_at) VALUES ('tv', ?, 'x')",
        (str(root / "garage"),),
    )
    action_id = _row(conn, "season", [str(here), str(there)], season=1, tmdb_id=SHOW.tmdb_id)

    deleted = _run(conn, action_id)["deleted"]

    assert (deleted, here.exists()) == ((0, True) if away else (1, False))
