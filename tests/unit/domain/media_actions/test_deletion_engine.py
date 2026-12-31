"""An admin's delete: the download engine forgets the title and mediaman removes its files under
the deletion guards; while the engine cannot be asked, nothing is deleted."""

from __future__ import annotations

import json
import os
import shutil
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from mediaman.domain.disks import claims
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    EngineError,
    EpisodeRef,
    MediaFile,
    QueueStatus,
    Release,
    TitleKey,
)
from mediaman.domain.engine.library import parted, store
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.media_actions import deletion
from mediaman.domain.media_actions.deletion import (
    DeletePlan,
    DeleteRefused,
    delete_confirm,
    delete_preview,
)
from mediaman.platform.storage import deletion as storage_deletion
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

    def forget_files(self, key, season=None, gone=None) -> tuple[MediaFile, ...]:
        assert self.conn is not None and not self.conn.in_transaction
        return super().forget_files(key, season, gone)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    for limiter in (
        deletion._DELETE_LIMITER,
        deletion._DELETES_WITHOUT_PASSWORD,
    ):
        limiter.reset()
    monkeypatch.setattr(current, "_published", [None])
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

    def unlink(path, roots, **aside):
        if str(path) in paths:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, roots, **aside)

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
        "SELECT target_id, last_error, confirmed_at FROM delete_intents ORDER BY id DESC"
    ).fetchone()
    return None if row is None else tuple(row)


@pytest.mark.parametrize(
    ("mode", "why"),
    [("on", current.STARTING), ("off", current.DOWNLOADS_OFF)],
)
def test_while_the_engine_cannot_be_asked_a_delete_says_why_and_removes_nothing(
    conn, root, monkeypatch, mode, why
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    if mode != "on":
        monkeypatch.setattr(current, "_published", [_Boom()])
    film = root / "Glass Harbour.mkv"
    film.write_bytes(b"x" * 100)
    _item(conn, "m1", [str(film)])

    with pytest.raises(DeleteRefused) as refused:
        _delete(conn, "m1")

    assert (refused.value.status, refused.value.message) == (503, why)
    assert film.exists()
    assert _exists(conn, "m1")
    assert _intent(conn) is None


def test_a_film_is_forgotten_by_the_engine_and_its_files_removed(conn, root, monkeypatch):
    engine = _engine(root, _Strict)
    engine.conn = conn
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", paths)

    result = _delete(conn, "m1")

    assert result.ids == ["m1"]
    assert not any(os.path.exists(p) for p in paths)
    assert engine.states([FILM])[FILM].evicted
    assert not _exists(conn, "m1")
    target, error, confirmed = _intent(conn)
    assert (target, error) == (f"movie:{FILM.tmdb_id}:", None)
    assert confirmed is not None


def test_a_file_with_another_link_is_deleted_and_counts_as_no_room(
    conn, root, tmp_path, monkeypatch
):
    engine = _engine(root)
    paths = _film(engine)
    os.link(paths[0], tmp_path / "other-link.mkv")
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", paths)

    _delete(conn, "m1")

    assert not os.path.exists(paths[0])
    booked = conn.execute(
        "SELECT space_reclaimed_bytes FROM audit_log WHERE action = 'deleted'"
    ).fetchone()
    assert not booked[0]


def test_two_links_that_both_go_are_room_once_in_the_preview_and_the_record(
    conn, root, monkeypatch
):
    engine = _engine(root)
    paths = _film(engine)
    other = str(Path(paths[0]).with_name("other-link.mkv"))
    os.link(paths[0], other)
    size = os.path.getsize(paths[0])
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", [paths[0], other])

    preview = delete_preview(
        conn, ["m1"], [], user="admin", role="admin", reauthed=True, secret_key="test-secret"
    )
    _delete(conn, "m1")

    # Plex's figure counts the file under both names.
    assert (preview.bytes_freed, preview.hardlinked) == (200 - size, False)
    booked = conn.execute(
        "SELECT space_reclaimed_bytes FROM audit_log WHERE action = 'deleted'"
    ).fetchone()
    assert booked[0] == size


def test_files_a_disk_gives_one_number_at_one_link_each_are_room_each(conn, root, monkeypatch):
    engine = _engine(root)
    paths = _season(engine)
    size = sum(os.path.getsize(p) for p in paths)
    look = deletion._look

    def one_number(found):
        return {
            path: os.stat_result((one.st_mode, 7, one.st_dev, 1, 0, 0, one.st_size, 0, 0, 0))
            for path, one in look(found).items()
        }

    monkeypatch.setattr(deletion, "_look", one_number)
    _switch_on(monkeypatch, engine)
    _item(conn, "s1", paths, season=1)

    preview = delete_preview(
        conn, ["s1"], [], user="admin", role="admin", reauthed=True, secret_key="test-secret"
    )
    _delete(conn, "s1")

    assert preview.bytes_freed == 100 * len(paths)
    booked = conn.execute(
        "SELECT space_reclaimed_bytes FROM audit_log WHERE action = 'deleted'"
    ).fetchone()
    assert booked[0] == size


def test_a_seasons_files_the_engine_gives_back_go_even_where_plex_lists_fewer(
    conn, root, monkeypatch
):
    engine = _engine(root)
    first, second = _season(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "s1", [first], season=1)

    _delete(conn, "s1")

    assert not os.path.exists(first)
    assert not os.path.exists(second)
    assert _intent(conn)[0] == f"tv:{SHOW.tmdb_id}:1"


def test_with_no_delete_folders_nothing_is_forgotten_or_removed(conn, root, monkeypatch):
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


def test_an_item_whose_files_are_not_recorded_yet_is_not_deleted(conn, root, monkeypatch):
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
    conn, root, tmp_path, monkeypatch
):
    engine = _engine(root, movies=tmp_path / "elsewhere")
    outside = _film(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", outside)

    with pytest.raises(DeleteRefused) as refused:
        _delete(conn, "m1")

    said = refused.value.message or ""
    assert "outside the folders mediaman may delete from" in said
    assert "/" not in said
    assert all(os.path.exists(p) for p in outside)
    assert not engine.states([FILM])[FILM].evicted


def test_a_file_holding_an_episode_of_another_season_stays_and_the_season_is_deleted(
    conn, root, monkeypatch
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
    conn, root, monkeypatch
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

    def forget_files(self, key, season=None, gone=None) -> tuple[MediaFile, ...]:
        if not self.failed:
            self.failed = True
            raise EngineError("the engine could not write")
        return super().forget_files(key, season, gone)


def test_a_forget_that_fails_after_the_files_went_is_finished_by_a_second_press(
    conn, root, monkeypatch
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
    conn, root, monkeypatch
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
        conn, verify_gone=build_verify_gone(conn), delete_roots=[str(root)]
    )

    assert resolved == 1
    assert engine.states([FILM])[FILM].evicted
    assert not _exists(conn, "m1")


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
    _item(conn, "s1", [shared], season=1)

    with pytest.raises(DeleteRefused) as refused:
        _delete(conn, "s1")

    assert "another season" in (refused.value.message or "")
    assert os.path.exists(shared)
    assert not engine.states([SHOW])[SHOW].evicted
    assert _intent(conn) is None


def test_a_file_in_a_folder_mediaman_cannot_write_is_refused_before_anything_is_forgotten(
    conn, root, monkeypatch
):
    engine = _engine(root)
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", paths)
    folder = os.path.dirname(paths[0])
    monkeypatch.setattr(os, "access", lambda path, mode: os.path.normpath(path) != folder)

    with pytest.raises(DeleteRefused) as refused:
        _delete(conn, "m1")

    assert "not allowed to change the folder" in (refused.value.message or "")
    assert all(os.path.exists(p) for p in paths)
    assert not engine.states([FILM])[FILM].evicted
    assert _intent(conn) is None


def test_another_folders_copy_found_by_its_id_alone_is_neither_removed_nor_forgotten(
    conn, root, monkeypatch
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


def test_a_symlink_is_never_removed_nor_its_title_forgotten(conn, root, monkeypatch):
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


@pytest.mark.parametrize("gone", ["empty", "missing"])
def test_nothing_is_forgotten_or_booked_while_the_library_folder_is_unmounted(
    conn, root, monkeypatch, gone
):
    engine = _engine(root)
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", paths)
    # What a dropped mount leaves behind: its mount point empty, or gone.
    shutil.rmtree(root)
    if gone == "empty":
        root.mkdir()

    with pytest.raises(DeleteRefused) as refused:
        _delete(conn, "m1")

    assert "not mounted" in (refused.value.message or "")
    assert not engine.states([FILM])[FILM].evicted
    assert _exists(conn, "m1")
    assert _intent(conn) is None


def _engine_film(conn, root) -> tuple[int, int]:
    """The film as the engine's tables have it, on a disk at *root*; its id and its folder's."""
    folder = store.add_root_folder(conn, "movie", str(root / "films"), "2026-01-01T00:00:00+00:00")
    movie = store.add_movie(
        conn,
        tmdb_id=FILM.tmdb_id,
        title="Glass Harbour",
        now="2026-01-01T00:00:00+00:00",
        root_folder_id=folder,
        path="Glass Harbour",
    )
    return movie, folder


def test_a_title_being_moved_cannot_be_deleted(conn, root, monkeypatch):
    engine = _engine(root)
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    _item(conn, "m1", paths)
    movie, _ = _engine_film(conn, root)
    conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, asked_at)"
        " VALUES ('movie', ?, 1, 2, 'room', 'copying', '2026-01-01')",
        (movie,),
    )
    conn.commit()

    with pytest.raises(DeleteRefused) as refused:
        _delete(conn, "m1")

    assert refused.value.message == claims.BEING_MOVED
    assert all(os.path.exists(p) for p in paths)
    assert _exists(conn, "m1")


def _stopped(*args, **kwargs):
    raise KeyboardInterrupt


def _with_a_parted_copy(conn, root, monkeypatch, away=None):
    """The film, and an older file it was parted from on a second disk: that disk, the file's id
    and where it is."""
    engine = _engine(root)
    paths = _film(engine)
    _switch_on(monkeypatch, engine)
    monkeypatch.setattr(deletion, "plex_sessions", lambda conn, key: [])
    _item(conn, "m1", paths)
    movie, _ = _engine_film(conn, root)
    other = root / "archive"
    folder = store.add_root_folder(conn, "movie", str(other), "2026-01-01T00:00:00+00:00")
    disk = conn.execute(
        "INSERT INTO engine_disks (name, path, away_since, added_at) VALUES ('Archive', ?, ?, '')",
        (str(other), away),
    ).lastrowid
    conn.execute("UPDATE engine_root_folders SET disk_id = ? WHERE id = ?", (disk, folder))
    old = store.add_movie_file(conn, movie, "old.mkv", "2026-01-01T00:00:00+00:00")
    conn.execute("UPDATE engine_movie_files SET root_folder_id = ? WHERE id = ?", (folder, old))
    conn.execute("UPDATE engine_movies SET file_id = NULL WHERE id = ?", (movie,))
    conn.execute(
        "INSERT INTO engine_parted_files VALUES ('movie', ?, ?, '', 'again', NULL)", (movie, old)
    )
    conn.commit()
    copy = other / "Glass Harbour" / "old.mkv"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(b"old")
    return disk, old, copy


@pytest.mark.parametrize(
    "cuts",
    [
        (),
        ("_run_delete",),
        ("_finalise_delete",),
        ("_drop_copies",),
        ("_run_delete", "_drop_copies"),
        ("_finalise_delete", "_drop_copies"),
    ],
    ids=" then ".join,
)
@pytest.mark.parametrize("away", [None, "2026-03-09T00:00:00+00:00"])
def test_a_delete_takes_the_copy_a_title_was_parted_from(conn, root, monkeypatch, away, cuts):
    from mediaman.web.repository.delete_intents import reconcile_pending_delete_intents

    _, old, copy = _with_a_parted_copy(conn, root, monkeypatch, away)

    def finish() -> None:
        reconcile_pending_delete_intents(conn, delete_roots=[str(root)])

    steps = [lambda: _delete(conn, "m1"), finish]
    for step, cut in zip(steps, cuts, strict=False):
        with monkeypatch.context() as patch:
            patch.setattr(deletion, cut, _stopped)
            with pytest.raises(KeyboardInterrupt):
                step()
        # Not booked yet: a booked delete is never looked at again.
        assert _exists(conn, "m1")
    if cuts:
        finish()
    else:
        _delete(conn, "m1")

    assert copy.exists() == bool(away)
    assert conn.execute("SELECT COUNT(*) FROM engine_parted_files").fetchone()[0] == 0
    assert store.get_movie_file(conn, old) is None


def test_a_second_copy_that_cannot_be_deleted_does_not_bring_a_deleted_title_back(
    conn, root, monkeypatch, caplog
):
    disk, old, copy = _with_a_parted_copy(conn, root, monkeypatch)
    copy.parent.chmod(0o555)
    try:
        _delete(conn, "m1")
    finally:
        copy.parent.chmod(0o755)

    parted.rejoin(conn, disk)

    assert copy.exists() and str(copy) in caplog.text
    assert conn.execute("SELECT file_id FROM engine_movies").fetchall()[0][0] is None
    assert store.get_movie_file(conn, old) is None
