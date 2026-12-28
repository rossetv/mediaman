"""What a delete takes and what it says, by a person and by the deletion pass alike: real files,
and the live engine's own tables."""

from __future__ import annotations

import json
import os
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from mediaman.domain.downloads import requested, titles
from mediaman.domain.engine import current, state
from mediaman.domain.engine.api import EngineError, TitleKey
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.eviction import aside, removing
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.library.scanner import deletions
from mediaman.domain.library.scanner.deletions import DeletionExecutor, recover_stuck_deletions
from mediaman.domain.library.scanner.repository import is_protected
from mediaman.domain.library.scanner.repository._protection import is_show_kept_pure
from mediaman.domain.library.scanner.repository.rekeyed import (
    carry_film_keeps,
    carry_show_keeps,
    carry_stray_keeps,
)
from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction
from mediaman.domain.media_actions import deletion
from mediaman.domain.media_actions.deletion import (
    DeletePlan,
    DeleteRefused,
    DeleteResult,
    Shown,
    delete_confirm,
)
from mediaman.platform.db import get_db
from mediaman.platform.storage import deletion as storage
from mediaman.shared.audit import log_audit
from mediaman.shared.time import now_iso
from mediaman.web.repository.delete_intents import (
    build_verify_gone,
    reconcile_pending_delete_intents,
)
from mediaman.web.repository.kept import KeepsAsRead, fetch_keep, fetch_show_kept_status
from mediaman.web.routes import library_api
from mediaman.web.routes.watch import title_admin
from tests.helpers.factories import (
    insert_admin_user,
    insert_kept_show,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
STAMP = NOW.isoformat()
SHOW = TitleKey("tv", 11)


class _Stopped(BaseException):
    """The process dies here."""


class World:
    def __init__(self, conn, media: Path) -> None:
        self.conn = conn
        self.films, self.tv = media / "films", media / "tv"
        for folder in (self.films, self.tv):
            folder.mkdir(parents=True)
            (folder / "keep.txt").write_text("x")
        self.roots = [str(self.films), str(self.tv)]
        self.film_root = store.add_root_folder(conn, "movie", str(self.films), STAMP)
        self.tv_root = store.add_root_folder(conn, "tv", str(self.tv), STAMP)
        parts = RuntimeParts(
            # No person waits for a search.
            connect=lambda: conn, runner=SimpleNamespace(waited_for=frozenset),
            grabber=None, watcher=None,
            client_for=lambda: None, mapper=PathMapper([]), slots={},
        )  # fmt: skip
        self.engine = LiveEngine(parts, clock=lambda: NOW)

    def write(self, path: Path, size: int) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return str(path)

    def film(self, name: str, tmdb: int, folder: str, file: str, *, listed=True, held=True) -> str:
        path = self.write(self.films / folder / file, 100)
        if held:
            film = store.add_movie(
                self.conn, tmdb_id=tmdb, title=name, now=STAMP,
                root_folder_id=self.film_root, path=folder,
            )  # fmt: skip
            store.add_movie_file(self.conn, film, file, STAMP, size_bytes=100)
        if listed:
            self.item(name, [path], tmdb=tmdb)
        return path

    def show(self, tmdb: int, folder: str) -> int:
        return store.add_series(
            self.conn, tmdb_id=tmdb, title="Salt Road", now=STAMP,
            root_folder_id=self.tv_root, path=folder, tvdb_id=tmdb + 9000,
        )  # fmt: skip

    def episode(self, series: int, season: int, number: int, folder="Salt Road", size=100) -> str:
        """An episode the engine imported: on disk and on its record."""
        episode = store.add_episode(self.conn, series, season, number, monitored=1)
        name = f"Season {season:02d}/Salt Road S{season:02d}E{number:02d}.mkv"
        path = self.write(self.tv / folder / name, size)
        store.add_episode_file(self.conn, episode, name, STAMP, size_bytes=size)
        return path

    def item(self, name, paths, *, tmdb=None, season=None) -> None:
        insert_media_item(
            self.conn, id=name, title=name, media_type="movie" if season is None else "tv_season",
            season_number=season, plex_rating_key=name, file_path=paths[0],
            show_rating_key=None if season is None else "show", file_size_bytes=100 * len(paths),
        )  # fmt: skip
        self.conn.execute(
            "UPDATE media_items SET tracked_files = ?, tmdb_id = ?, tvdb_id = ? WHERE id = ?",
            (
                json.dumps([{"path": p, "size": 100} for p in paths]),
                tmdb,
                None if season is None else tmdb + 9000,
                name,
            ),
        )
        self.conn.execute(
            "INSERT OR IGNORE INTO settings (key, value, updated_at)"
            " VALUES ('plex_libraries', '[\"1\"]', '2026-01-01')"
        )
        self.conn.commit()

    def listed(self, name: str) -> tuple[int, list[str]] | None:
        row = self.conn.execute(
            "SELECT file_size_bytes, tracked_files FROM media_items WHERE id = ?", (name,)
        ).fetchone()
        return row and (row[0], [entry["path"] for entry in json.loads(row[1])])

    def held(self, season: int = 1) -> list[str]:
        return [f.path for f in self.engine.files_of(SHOW, season)]

    def history(self, *actions: str) -> list[str]:
        marks = ", ".join("?" for _ in actions)
        rows = self.conn.execute(
            f"SELECT detail FROM audit_log WHERE action IN ({marks}) ORDER BY id", actions
        )
        return [row[0] for row in rows]

    def booked(self) -> int:
        return len(self.history("deleted", "evicted"))


@pytest.fixture
def world(conn, tmp_path, monkeypatch):
    made = World(conn, tmp_path / "media")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", ":".join(made.roots))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [made.engine])
    monkeypatch.setattr(deletion, "_LOCAL_GONE_WAIT_SECONDS", 0)
    deletion._DELETE_LIMITER.reset()
    nothing = PlayingNow(frozenset(), frozenset(), True)
    with patch.object(deletion, "playing_now", return_value=nothing):
        yield made


def _confirm(conn, *names: str, even_if_kept=None, **plan) -> DeleteResult:
    return delete_confirm(
        conn, DeletePlan(names, None, **plan), user="ann", role="admin", via="web", reauthed=True,
        even_if_playing=False, secret_key="x", even_if_kept=even_if_kept,
    )  # fmt: skip


def press(conn, *names: str, **plan) -> str:
    """A person deletes the items; what the answer says."""
    try:
        return _confirm(conn, *names, **plan).message
    except DeleteRefused as refused:
        return f"{refused.error}: {refused.message}"


def evict(conn, name: str) -> str:
    """The deletion pass takes the item; what History says of it, booked or not."""
    row = conn.execute(
        "SELECT id FROM scheduled_actions WHERE media_item_id = ? AND action = 'scheduled_deletion'",
        (name,),
    ).fetchone()
    action = row["id"] if row else schedule_eviction(conn, name, "for:Lantern Bay", now_iso())
    conn.commit()
    DeletionExecutor(conn=conn).execute(only={action})
    rows = conn.execute("SELECT action, detail FROM audit_log WHERE media_item_id = ?", (name,))
    return "\n".join(f"{r['action']}: {r['detail']}" for r in rows)


both_doors = pytest.mark.parametrize("delete", [press, evict])


def _meanwhile(monkeypatch, then: Callable[[], object]) -> None:
    """*then* happens once, right after what goes was removed."""
    real, done = storage.delete_tracked_files, []

    def remove(*args, **kwargs):
        result = real(*args, **kwargs)
        if not done:
            done.append(True)
            then()
        return result

    monkeypatch.setattr(deletion, "delete_tracked_files", remove)
    monkeypatch.setattr(deletions, "delete_tracked_files", remove)
    # *then* uses the test's own connection.
    monkeypatch.setattr(deletions, "remove", lambda work, note, **_: work(note))


def _before_the_removal(monkeypatch, then: Callable[[], object]) -> None:
    """*then* happens once, when what goes is worked out and nothing is removed yet."""
    real, done = storage.delete_tracked_files, []

    def remove(*args, **kwargs):
        if not done:
            done.append(True)
            then()
        return real(*args, **kwargs)

    monkeypatch.setattr(deletion, "delete_tracked_files", remove)
    monkeypatch.setattr(deletions, "delete_tracked_files", remove)


def _dies_after(monkeypatch, files: int) -> None:
    real, gone = storage._unlink_regular_file, []

    def unlink(path, roots, **aside):
        if len(gone) == files:
            raise _Stopped
        gone.append(path)
        return real(path, roots, **aside)

    monkeypatch.setattr(storage, "_unlink_regular_file", unlink)


def _restart(world: World) -> None:
    """What a start and the first pass after it do with whatever was cut short."""
    recover_stuck_deletions(world.conn, book=False)
    world.conn.commit()
    reconcile_pending_delete_intents(
        world.conn, build_verify_gone(world.conn), delete_roots=world.roots
    )
    for (action,) in world.conn.execute("SELECT id FROM scheduled_actions").fetchall():
        DeletionExecutor(conn=world.conn).execute(only={action})


# --- Only the title's own files -------------------------------------------------------


@both_doors
@pytest.mark.parametrize("library", ["1", "3", None], ids=["its own", "another's", "not known"])
def test_a_file_of_another_size_goes_only_by_the_engines_record_of_the_library(
    world, delete, library
):
    """As after an upgrade Plex has not read yet: the engine has the new file on record."""
    path = world.film("alpha", 1, "Alpha", "Alpha.mkv")
    world.write(Path(path), 300)
    world.conn.execute("UPDATE engine_movie_files SET size_bytes = 300")
    world.conn.execute("UPDATE engine_movies SET plex_library_id = ?", (library,))
    world.conn.commit()

    said = delete(world.conn, "alpha")

    assert os.path.exists(path) == (library != "1"), said


@both_doors
@pytest.mark.parametrize("size", [100, 70], ids=["as recorded", "another"])
def test_a_file_plex_does_not_list_goes_only_as_the_engine_has_it_on_record(world, delete, size):
    show = world.show(11, "Salt Road")
    listed = world.episode(show, 1, 1)
    extra = world.episode(show, 1, 2)
    world.item("s1", [listed], tmdb=11, season=1)
    world.write(Path(extra), size)

    said = delete(world.conn, "s1")

    assert [os.path.exists(p) for p in (listed, extra)] == [size == 70] * 2, said


@both_doors
@pytest.mark.parametrize("listed", [True, False], ids=["in the library", "not yet"])
def test_of_two_films_in_one_folder_only_the_deleted_one_goes(world, delete, listed):
    other = world.film("alpha", 1, "Pair", "Alpha.mkv", listed=listed)
    mine = world.film("beta", 2, "Pair", "Beta.mkv")

    delete(world.conn, "beta")

    assert os.path.exists(other) and not os.path.exists(mine)
    assert world.booked() == 1
    assert [f.path for f in world.engine.files_of(TitleKey("movie", 1))] == [other]


@both_doors
def test_of_two_shows_in_one_folder_only_the_deleted_ones_season_goes(world, delete):
    older, newer = world.show(11, "Salt Road"), world.show(12, "Salt Road")
    other, mine = world.episode(older, 1, 1), world.episode(newer, 1, 5)
    world.item("new", [mine], tmdb=12, season=1)

    delete(world.conn, "new")

    assert os.path.exists(other) and not os.path.exists(mine)
    assert world.held() == [other]


@both_doors
@pytest.mark.parametrize("held", [True, False], ids=["the engine holds it", "Plex alone lists it"])
def test_a_folder_that_is_a_link_to_another_films_never_takes_that_films_file(world, delete, held):
    other = world.film("reed", 2, "Reed (2021)", "Film.mkv", held=held)
    os.symlink(world.films / "Reed (2021)", world.films / "Glass (2020)")
    world.item("glass", [str(world.films / "Glass (2020)" / "Film.mkv")], tmdb=1)

    said = delete(world.conn, "glass")

    assert os.path.exists(other) and world.booked() == 0
    assert "another title" in said.lower()


@both_doors
def test_a_film_plex_has_matched_to_another_title_says_how_to_put_it_right(world, delete):
    path = world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    world.conn.execute("UPDATE media_items SET tmdb_id = 77")
    world.conn.commit()

    assert "correct its match in Plex" in delete(world.conn, "glass")

    assert os.path.exists(path) and world.booked() == 0


@both_doors
@pytest.mark.parametrize("name", ["GLASS.mkv", "Cafe\u0301.mkv"], ids=["letter case", "accents"])
def test_one_file_two_items_spell_differently_stays_with_the_other(world, delete, name):
    path = world.film("glass", 1, "Glass (2020)", unicodedata.normalize("NFC", name))
    other = str(Path(path).with_name(name if name != "GLASS.mkv" else "glass.mkv"))
    if not os.path.exists(other):
        pytest.skip("this disk tells the two spellings apart")
    world.item("reed", [other], tmdb=2)

    said = delete(world.conn, "reed")

    assert os.path.exists(path) and world.booked() == 0
    assert "another title" in said.lower()


@both_doors
def test_two_hard_links_of_one_file_both_go_at_once(world, delete):
    path = world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    copy = path.replace("Glass.mkv", "Glass copy.mkv")
    os.link(path, copy)
    _lists(world, "glass", [path, copy])

    delete(world.conn, "glass")

    assert not os.path.exists(path) and not os.path.exists(copy)
    assert world.booked() == 1


# --- What goes is worked out once ------------------------------------------------------


@both_doors
def test_an_episode_that_comes_while_its_season_is_deleted_stays_and_is_told(
    world, delete, monkeypatch
):
    show = world.show(11, "Salt Road")
    first = world.episode(show, 1, 1)
    world.item("s1", [first], tmdb=11, season=1)
    came = []
    _meanwhile(monkeypatch, lambda: came.append(world.episode(show, 1, 2)))

    said = delete(world.conn, "s1")

    assert os.path.exists(came[0]) and not os.path.exists(first)
    assert "S01E02" in said and world.booked() == 1
    assert world.held() == came  # so that a later delete finds it


@both_doors
def test_a_file_added_and_one_that_took_the_name_of_what_went_are_counted_as_one_kind(
    world, delete, monkeypatch
):
    show = world.show(11, "Salt Road")
    first = world.episode(show, 1, 1)
    world.item("s1", [first], tmdb=11, season=1)

    def came():
        world.write(Path(first), 300)
        world.episode(show, 1, 2)

    _meanwhile(monkeypatch, came)

    said = delete(world.conn, "s1")

    assert "2 files" in said and "came" in said
    assert os.path.getsize(first) == 300 and len(world.held()) == 2


@both_doors
def test_a_new_copy_of_the_same_name_is_not_taken_for_the_one_worked_out(
    world, delete, monkeypatch
):
    path = world.film("glass", 1, "Glass (2020)", "Glass.mkv")

    def replaced():
        os.unlink(path)
        world.write(Path(path), 9000)

    _before_the_removal(monkeypatch, replaced)

    said = delete(world.conn, "glass")

    assert os.path.getsize(path) == 9000
    assert world.booked() == 0 and "meanwhile" in said


@both_doors
def test_a_film_whose_file_was_replaced_since_the_scan_waits_for_one(world, delete):
    old = world.film("glass", 1, "Glass (2020)", "Glass 720p.mkv")
    new = world.write(world.films / "Glass (2020)" / "Glass 2160p.mkv", 9000)
    os.unlink(old)
    store.add_movie_file(world.conn, 1, "Glass 2160p.mkv", STAMP, size_bytes=9000)
    store.remove_file(world.conn, "movie", 1)

    assert "last library scan" in delete(world.conn, "glass")

    assert os.path.exists(new) and world.booked() == 0


def test_the_seasons_of_one_press_are_all_checked_before_the_first_goes(world):
    show = world.show(11, "Salt Road")
    first, second = (world.episode(show, season, 1) for season in (1, 2))
    world.item("s1", [first], tmdb=11, season=1)
    world.item("s2", [second], tmdb=11, season=2)
    os.rename(second, second + ".moved")

    press(world.conn, "s1", "s2")

    assert os.path.exists(first) and world.booked() == 0


# --- A restart -----------------------------------------------------------------------


@both_doors
@pytest.mark.parametrize("gone", [0, 1, 2])
def test_a_delete_a_restart_cut_short_is_finished_with_the_file_only_the_engine_had(
    world, delete, monkeypatch, gone
):
    show = world.show(11, "Salt Road")
    first, second = world.episode(show, 1, 1), world.episode(show, 1, 2)
    world.item("s1", [first], tmdb=11, season=1)
    with monkeypatch.context() as dying:
        _dies_after(dying, gone)
        if gone == 2:
            dying.setattr(deletion, "still_on_disk", _raises(_Stopped), raising=False)
            dying.setattr(DeletionExecutor, "_commit_record", _raises(_Stopped))
        with pytest.raises(_Stopped):
            delete(world.conn, "s1")
    world.conn.rollback()

    _restart(world)

    assert not os.path.exists(first) and not os.path.exists(second)
    assert world.booked() == 1 and world.held() == []


def test_a_film_whose_file_went_is_booked_and_forgotten_though_its_folder_was_left_empty(
    world, monkeypatch
):
    world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    with monkeypatch.context() as dying:
        dying.setattr(deletion, "_remove_bare_folders", _raises(_Stopped))
        with pytest.raises(_Stopped):
            press(world.conn, "glass")

    _restart(world)

    film = TitleKey("movie", 1)
    assert world.listed("glass") is None and world.booked() == 1
    assert world.engine.states([film])[film].evicted


def test_a_delete_the_engine_did_not_forget_leaves_an_episode_that_came_on_its_record(
    world, monkeypatch
):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    came = []
    with monkeypatch.context() as failing:
        _meanwhile(failing, lambda: came.append(world.episode(show, 1, 2)))
        failing.setattr(LiveEngine, "forget_files", _raises(EngineError("busy")))
        assert "did not forget" in press(world.conn, "s1")

    _restart(world)

    assert world.held() == came and os.path.exists(came[0])
    assert world.booked() == 1


def _raises(error):
    def fail(*_args, **_kwargs):
        raise error

    return fail


def _cut_short_with_one_left(world, monkeypatch) -> tuple[str, str]:
    show = world.show(11, "Salt Road")
    files = [world.episode(show, 1, 1), world.episode(show, 1, 2)]
    world.item("s1", files, tmdb=11, season=1)
    with monkeypatch.context() as dying:
        _dies_after(dying, 1)
        with pytest.raises(_Stopped):
            press(world.conn, "s1")
    [left] = [path for path in files if os.path.exists(path)]
    [gone] = [path for path in files if path != left]
    return left, gone


@pytest.mark.parametrize("gone", [0, 1])
def test_the_start_finishes_every_season_of_a_delete_cut_short(world, monkeypatch, gone):
    _two_seasons(world)
    files = [*world.held(1), *world.held(2)]
    with monkeypatch.context() as dying:
        _dies_after(dying, gone)
        with pytest.raises(_Stopped):
            press(world.conn, "s1", "s2", whole_show=True)
    world.conn.rollback()

    _restart(world)

    assert not any(map(os.path.exists, files))
    assert world.booked() == 2 and world.listed("s2") is None
    store.add_season(world.conn, 1, 3, now=STAMP)
    assert not _third(world).wanted


@pytest.mark.parametrize("by", ["a request", "one more ask", "the title page"])
def test_the_start_leaves_a_show_wanted_that_was_asked_for_since_its_delete_was_cut_short(
    world, monkeypatch, by
):
    show = _two_seasons(world)
    with monkeypatch.context() as dying:
        _dies_after(dying, 1)
        with pytest.raises(_Stopped):
            press(world.conn, "s1", "s2", whole_show=True)
    world.conn.rollback()
    world.conn.execute("UPDATE delete_intents SET started_at = '2026-03-05T00:00:00+00:00'")
    store.add_season(world.conn, show, 3, now=STAMP)
    store.add_episode(world.conn, show, 3, 1, monitored=1)
    if by == "a request":
        world.conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at, role)"
            " VALUES ('aoife', 'x', '2020', 'viewer')"
        )
        requested.record(world.conn, "aoife", "tv", SHOW.tmdb_id, NOW, asked_for=frozenset({3}))
    elif by == "one more ask":  # of somebody whose request was open already
        log_audit(world.conn, f"tvdb:{SHOW.tmdb_id + 9000}:s3", "downloaded", "x", actor="aoife")
    else:
        world.conn.commit()
        wanted.redownload_series(world.conn, show, {3}, STAMP)
    world.conn.commit()

    _restart(world)

    assert world.booked() == 2
    assert _third(world).wanted and not _third(world).evicted


def test_the_start_keeps_a_season_kept_since_the_delete_of_several_was_cut_short(
    world, monkeypatch
):
    _two_seasons(world)
    [second] = world.held(2)
    with monkeypatch.context() as dying:
        _dies_after(dying, 0)
        with pytest.raises(_Stopped):
            press(world.conn, "s1", "s2")
    insert_scheduled_action(world.conn, media_item_id="s2", action="protected_forever", token="t")

    _restart(world)

    assert os.path.exists(second) and world.booked() == 1
    assert "kept" in world.history("delete_failed")[0]


def test_the_seasons_a_failed_delete_never_came_to_are_not_deleted_later(world, monkeypatch):
    _two_seasons(world)
    [first], [second] = world.held(1), world.held(2)
    with monkeypatch.context() as locked:
        _refuse_unlink_of(locked, first)
        press(world.conn, "s1", "s2")

    _restart(world)

    assert os.path.exists(first) and os.path.exists(second)
    assert world.booked() == 0


def test_a_season_cut_short_before_is_still_finished_after_a_press_that_failed_ahead_of_it(
    world, monkeypatch
):
    left, _ = _cut_short_with_one_left(world, monkeypatch)
    world.item("s2", [world.episode(1, 2, 1)], tmdb=11, season=2)
    with monkeypatch.context() as locked:
        _refuse_unlink_of(locked, world.held(2)[0])
        press(world.conn, "s2", "s1")

    _restart(world)

    assert not os.path.exists(left) and world.listed("s1") is None


def test_the_start_removes_no_file_put_there_since_the_delete_was_cut_short(world, monkeypatch):
    left, _ = _cut_short_with_one_left(world, monkeypatch)
    os.unlink(left)
    world.write(Path(left), 9000)

    _restart(world)

    assert os.path.getsize(left) == 9000
    assert world.booked() == 0
    assert world.listed("s1") == (9000, [left])


def test_the_start_removes_nothing_more_of_a_season_kept_since(world, monkeypatch):
    left, _ = _cut_short_with_one_left(world, monkeypatch)
    insert_scheduled_action(world.conn, media_item_id="s1", action="protected_forever", token="t")

    _restart(world)

    assert os.path.exists(left) and world.booked() == 0
    assert world.listed("s1") == (100, [left])
    assert "kept" in world.history("delete_failed")[0]


@pytest.mark.parametrize("whose", ["library", "engine"])
def test_the_start_leaves_a_recorded_file_that_is_another_titles_by_then(world, monkeypatch, whose):
    files = [
        world.write(world.tv / "Salt Road" / name, 100)
        for name in ("A/1.mkv", "A/2.mkv", "B/3.mkv")
    ]
    world.item("s1", files, tmdb=11, season=1)
    with monkeypatch.context() as dying:
        _dies_after(dying, 1)
        with pytest.raises(_Stopped):
            press(world.conn, "s1")
    theirs = files[2]
    assert os.path.exists(theirs)
    _lists(world, "s1", files[:2])
    if whose == "library":
        world.item("s2", [theirs], tmdb=11, season=2)
    else:
        episode = store.add_episode(world.conn, world.show(12, "Salt Road/B"), 1, 1)
        store.add_episode_file(world.conn, episode, "3.mkv", STAMP, size_bytes=100)
    world.conn.commit()

    _restart(world)

    assert [os.path.exists(path) for path in files] == [False, False, True]
    assert world.listed("s1") is None and world.booked() == 1
    assert "3.mkv" in world.history("delete_incomplete")[0]


def _lists(world, name: str, paths: list[str]) -> None:
    world.conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = ?",
        (json.dumps([{"path": p, "size": 100} for p in paths]), name),
    )
    world.conn.commit()


def test_the_start_books_nothing_of_a_season_whose_folder_was_moved_and_scanned_since(
    world, monkeypatch
):
    left, _ = _cut_short_with_one_left(world, monkeypatch)
    moved = left.replace("/Salt Road/", "/Salt Road (2001)/")
    os.rename(world.tv / "Salt Road", world.tv / "Salt Road (2001)")
    _lists(world, "s1", [moved])

    _restart(world)

    assert os.path.exists(moved) and world.booked() == 0
    assert world.listed("s1")[1] == [moved]


def test_the_start_keeps_a_season_with_an_episode_the_library_listed_since(world, monkeypatch):
    left, _ = _cut_short_with_one_left(world, monkeypatch)
    came = world.write(Path(left).with_name("Salt Road S01E09.mkv"), 300)
    _lists(world, "s1", [left, came])

    _restart(world)

    assert not os.path.exists(left) and os.path.exists(came)
    assert world.listed("s1") == (100, [came]) and world.booked() == 0


@pytest.mark.parametrize("how", ["plays", "played as mediaman stopped", "Plex cannot say"])
def test_the_start_waits_with_a_delete_while_its_title_is_watched(world, monkeypatch, how):
    left, _ = _cut_short_with_one_left(world, monkeypatch)
    playing = PlayingNow(
        frozenset({"s1"} if how == "plays" else ()), frozenset(), "Plex" not in how
    )
    if how == "played as mediaman stopped":
        world.conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at, role)"
            " VALUES ('aoife', 'x', '2020', 'viewer')"
        )
        world.conn.execute(
            "INSERT INTO watch_progress (username, rating_key, media_item_id, updated_at)"
            " VALUES ('aoife', 'e2', 's1', ?)",
            (now_iso(),),
        )
        world.conn.commit()

    with patch.object(deletion, "playing_now", return_value=playing):
        _restart(world)

    assert os.path.exists(left) and world.booked() == 0
    assert "once" in world.history("delete_incomplete")[0]

    world.conn.execute("UPDATE watch_progress SET updated_at = ?", (STAMP,))
    world.conn.commit()
    _restart(world)

    assert not os.path.exists(left) and world.booked() == 1


def test_the_start_waits_with_a_delete_while_the_disk_is_away_and_finishes_it_after(
    world, monkeypatch
):
    left, _ = _cut_short_with_one_left(world, monkeypatch)
    away = world.tv.with_name("away")
    os.rename(world.tv, away)
    world.tv.mkdir()

    _restart(world)
    _restart(world)

    assert world.listed("s1") is not None and world.booked() == 0
    assert len(world.history("delete_incomplete")) == 1

    world.tv.rmdir()
    os.rename(away, world.tv)
    _restart(world)

    assert not os.path.exists(left)
    assert world.listed("s1") is None and world.booked() == 1


# --- Nothing removed is not called deleted -------------------------------------------------


@both_doors
def test_a_film_renamed_by_hand_waits_for_a_scan_and_keeps_its_record(world, delete):
    path = world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    os.rename(path, path + ".renamed.mkv")

    said = delete(world.conn, "glass")

    assert "scan" in said and world.booked() == 0
    assert world.listed("glass") == (100, [path])
    film = TitleKey("movie", 1)
    assert [f.path for f in world.engine.files_of(film)] == [path]
    assert not world.engine.states([film])[film].evicted


def _refuse_unlink_of(monkeypatch, stuck: str) -> None:
    real = storage._unlink_regular_file

    def unlink(path, roots, **aside):
        if str(path) == stuck:
            raise PermissionError(1, "Operation not permitted", stuck)
        return real(path, roots, **aside)

    monkeypatch.setattr(storage, "_unlink_regular_file", unlink)


def _reclaimed(conn) -> int:
    return conn.execute(
        "SELECT SUM(space_reclaimed_bytes) FROM audit_log "
        "WHERE action IN ('deleted', 'evicted', 'delete_failed')"
    ).fetchone()[0]


def test_a_delete_that_fails_half_way_says_what_went_and_lists_what_stayed(world, monkeypatch):
    show = world.show(11, "Salt Road")
    files = [world.episode(show, 1, number) for number in (1, 2, 3)]
    world.item("s1", files, tmdb=11, season=1)
    with monkeypatch.context() as locked:
        _refuse_unlink_of(locked, files[1])
        said = press(world.conn, "s1")

    assert "2 of 3 files were deleted" in said and "S01E02" in said
    assert world.listed("s1") == (100, [files[1]])
    assert world.held() == [files[1]]
    assert _reclaimed(world.conn) == 200
    [season] = world.engine.states([SHOW])[SHOW].seasons
    assert season.evicted and season.with_file == 1

    press(world.conn, "s1")

    assert not os.path.exists(files[1]) and world.listed("s1") is None and world.held() == []
    assert _reclaimed(world.conn) == 300


def test_a_refusal_among_several_seasons_names_the_season_and_leaves_the_title_to_be_said(world):
    show = world.show(11, "Salt Road")
    paths = [world.episode(show, season, 1) for season in (1, 2)]
    for season, path in enumerate(paths, 1):
        world.item(f"s{season}", [path], tmdb=11, season=season)
    world.item("other", [paths[1]], tmdb=77)
    world.conn.execute("UPDATE media_items SET title = 'Salt Road' WHERE id != 'other'")
    world.conn.commit()

    with pytest.raises(DeleteRefused) as refused:
        _confirm(world.conn, "s1", "s2")

    assert refused.value.title == "Salt Road"
    assert refused.value.message.startswith("Season 2: ")
    assert "Salt Road" not in refused.value.message


def test_a_season_that_failed_after_another_went_is_the_one_said_to_have_failed(world, monkeypatch):
    _two_seasons(world)
    _refuse_unlink_of(monkeypatch, world.held(2)[0])

    with pytest.raises(DeleteRefused) as refused:
        _confirm(world.conn, "s1", "s2")

    assert refused.value.deleted == ["s1"]
    assert refused.value.message.startswith("Season 2: Nothing was deleted")


def test_the_pass_that_fails_half_way_takes_what_went_off_the_engines_record(world, monkeypatch):
    show = world.show(11, "Salt Road")
    files = [world.episode(show, 1, number) for number in (1, 2)]
    world.item("s1", files, tmdb=11, season=1)
    with monkeypatch.context() as locked:
        _refuse_unlink_of(locked, files[1])
        assert "Not deleted yet" in evict(world.conn, "s1")

    assert world.held() == [files[1]] and world.booked() == 0


# --- Two at once -----------------------------------------------------------------------


def test_a_second_press_during_the_delete_books_nothing_and_a_later_one_is_told_it_is_done(
    world, monkeypatch
):
    world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    second = []
    _before_the_removal(monkeypatch, lambda: second.append(press(world.conn, "glass")))

    assert press(world.conn, "glass").startswith("Deleted")

    assert "already being deleted" in second[0]
    assert world.booked() == 1
    assert "already deleted" in press(world.conn, "glass")


def test_the_pass_leaves_a_film_a_person_is_deleting(world, monkeypatch):
    world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    _before_the_removal(monkeypatch, lambda: evict(world.conn, "glass"))

    assert press(world.conn, "glass").startswith("Deleted")

    assert world.booked() == 1


# --- A disk that is not there ------------------------------------------------------------


@both_doors
def test_a_disk_that_goes_away_during_the_delete_books_nothing(world, delete, monkeypatch):
    path = world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    away = world.films.with_name("away")

    def unmounted():
        os.rename(world.films, away)
        world.films.mkdir()

    _before_the_removal(monkeypatch, unmounted)

    delete(world.conn, "glass")

    film = TitleKey("movie", 1)
    assert world.booked() == 0 and world.listed("glass") == (100, [path])
    assert not world.engine.states([film])[film].evicted

    world.films.rmdir()
    os.rename(away, world.films)
    _restart(world)

    assert not os.path.exists(path) and world.booked() == 1


@both_doors
def test_a_disk_that_answers_with_an_error_is_not_a_missing_file(world, delete, monkeypatch):
    path = world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    real = os.lstat

    def lstat(asked, *args, **kwargs):
        if str(asked) == path:
            raise OSError(5, "Input/output error", path)
        return real(asked, *args, **kwargs)

    with monkeypatch.context() as broken:
        broken.setattr(os, "lstat", lstat)
        assert "could not be read" in delete(world.conn, "glass")

    film = TitleKey("movie", 1)
    assert os.path.exists(path)
    assert world.booked() == 0 and world.listed("glass") is not None
    assert [f.path for f in world.engine.files_of(film)] == [path]


# --- Every season of a show ---------------------------------------------------------------


def _two_seasons(world) -> int:
    show = world.show(11, "Salt Road")
    for season in (1, 2):
        world.item(f"s{season}", [world.episode(show, season, 1)], tmdb=11, season=season)
    return show


def _third(world):
    [third] = [s for s in world.engine.states([SHOW])[SHOW].seasons if s.number == 3]
    return third


@pytest.mark.parametrize(("seasons", "wanted"), [((1, 2), False), ((1,), True)])
def test_a_show_is_followed_no_more_once_all_its_seasons_go_in_one_delete(world, seasons, wanted):
    show = _two_seasons(world)

    press(world.conn, *(f"s{season}" for season in seasons))
    store.add_season(world.conn, show, 3, now=STAMP)

    assert _third(world).wanted is wanted


@pytest.mark.parametrize("third", ["wanted", "downloading", "imported"])
def test_a_show_with_another_season_wanted_or_there_stays_followed(world, third):
    show = _two_seasons(world)
    if third == "imported":
        path = world.episode(show, 3, 1)
        world.conn.execute("UPDATE engine_seasons SET monitored = 0 WHERE season_number = 3")
    else:
        episode = store.add_episode(world.conn, show, 3, 1, monitored=1)
    if third == "downloading":
        world.conn.execute("UPDATE engine_seasons SET monitored = 0 WHERE season_number = 3")
        world.conn.commit()
        grab = state.begin_grab(
            world.conn, tracking_id="t1", kind="tv", title_id=show, release_title="Salt.Road.S03",
            origin="press", now=STAMP, episode_ids=[episode],
        )  # fmt: skip
        state.set_grab_state(world.conn, grab, "downloading", STAMP)
    world.conn.commit()

    press(world.conn, "s1", "s2")

    assert not _third(world).evicted
    if third == "imported":
        assert world.held(3) == [path]
    if third == "downloading":
        assert state.get_grab(world.conn, grab)["state"] == "downloading"


@pytest.mark.parametrize("shown", [(1, 200), (1, 100), (2, 100)])
def test_a_season_is_deleted_only_as_it_was_shown_and_asked_for_again_its_new_file_stays(
    world, shown
):
    show = world.show(11, "Salt Road")
    path = world.episode(show, 1, 1)
    world.item("s1", [path], tmdb=11, season=1)
    build = titles.built_generation()

    said = press(world.conn, "s1", shown={"s1": Shown(*shown)})

    if shown != (1, 100):
        assert said.startswith("plan_changed") and os.path.exists(path)
        assert titles.built_generation() == build
        return
    assert not os.path.exists(path)
    assert titles.built_generation() > build, "Downloads reads anew what is on its way"
    # Asked for again at once: the copy that comes has the name of the one that went.
    runner = SimpleNamespace(press=lambda *_a, **_k: True, waited_for=frozenset)
    world.engine._parts = replace(world.engine._parts, runner=runner)
    world.engine.set_wanted(SHOW, True, frozenset({1}))
    assert world.engine.states([SHOW])[SHOW].seasons[0].wanted
    world.write(Path(path), 300)
    store.add_episode_file(world.conn, 1, "Season 01/Salt Road S01E01.mkv", STAMP, size_bytes=300)
    world.conn.commit()
    reconcile_pending_delete_intents(
        world.conn, build_verify_gone(world.conn), delete_roots=world.roots
    )
    assert os.path.getsize(path) == 300 and world.held() == [path]


def _keep_show(world) -> dict[str, KeepsAsRead]:
    insert_kept_show(world.conn, show_rating_key="show", action="protected_forever")
    world.conn.commit()
    return {"s1": KeepsAsRead(show=fetch_show_kept_status(world.conn, "show"))}


def _show_kept(world) -> bool:
    return world.conn.execute("SELECT 1 FROM kept_shows").fetchone() is not None


@pytest.mark.parametrize("whole_show", [True, False])
@pytest.mark.parametrize("coming", [True, False])
def test_a_kept_show_keeps_its_keep_while_a_season_is_still_to_come(world, whole_show, coming):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    if coming:
        store.add_episode(world.conn, show, 2, 1, monitored=1)
        world.conn.commit()
        insert_admin_user(world.conn, username="bea", role="viewer")
        requested.record_ask(world.conn, "bea", "tv", 11, NOW, asked_for=frozenset({2}))

    press(world.conn, "s1", whole_show=whole_show, even_if_kept=_keep_show(world))

    assert world.listed("s1") is None
    assert _show_kept(world) is coming


@pytest.mark.parametrize("coming", [True, False])
def test_a_delete_booked_later_ends_the_show_keep_by_the_same_rule(world, coming):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    if coming:
        store.add_episode(world.conn, show, 2, 1, monitored=1)
        insert_admin_user(world.conn, username="bea", role="viewer")
        requested.record_ask(world.conn, "bea", "tv", 11, NOW, asked_for=frozenset({2}))
        world.conn.commit()
    read = _keep_show(world)
    with (
        patch.object(deletion, "_finalise_delete", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        _confirm(world.conn, "s1", even_if_kept=read)

    reconcile_pending_delete_intents(
        world.conn, build_verify_gone(world.conn), delete_roots=world.roots
    )

    assert world.listed("s1") is None
    assert _show_kept(world) is coming


def test_a_kept_show_keeps_its_keep_while_its_next_season_is_only_announced(world):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    store.add_episode(world.conn, show, 2, 1, monitored=1, air_date_utc="2027-01-01T00:00:00Z")
    world.conn.commit()

    press(world.conn, "s1", even_if_kept=_keep_show(world))

    assert world.listed("s1") is None
    assert _show_kept(world)


def test_a_kept_title_booked_later_leaves_history_its_removed_keep(world):
    world.film("Heat", 5, "Heat", "Heat.mkv")
    insert_scheduled_action(
        world.conn, media_item_id="Heat", action="protected_forever", token="kept-heat"
    )
    world.conn.commit()
    read = {"Heat": KeepsAsRead(fetch_keep(world.conn, "Heat"), None)}
    with (
        patch.object(deletion, "_finalise_delete", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        _confirm(world.conn, "Heat", even_if_kept=read)

    reconcile_pending_delete_intents(
        world.conn, build_verify_gone(world.conn), delete_roots=world.roots
    )

    assert world.listed("Heat") is None
    (said,) = world.conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'unprotected'"
    ).fetchone()
    assert said == "Protection removed from 'Heat' by mediaman"


@pytest.mark.parametrize("kept", [True, False])
def test_a_disk_that_goes_mid_delete_promises_no_finish_of_a_kept_season(world, kept):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    read = _keep_show(world) if kept else None

    with (
        patch.object(deletion, "delete_tracked_files", side_effect=OSError("gone")),
        patch.object(deletion, "_what_is_left", return_value=("The disk is not there", {"x"})),
    ):
        said = press(world.conn, "s1", even_if_kept=read)

    assert ("mediaman finishes it" in said) is not kept
    assert ("It is kept: press Delete again" in said) is kept


def _delete_all_here(world, app_factory, authed_client, client=None) -> str:
    """An admin deletes season 1, all that is here of the show, from its page."""
    client = client or authed_client(app_factory(library_api.router, conn=world.conn), world.conn)
    parts = world.engine._parts
    # The route runs on a thread of its own, and the engine on that thread's connection.
    world.engine._parts = replace(parts, connect=get_db)
    answer = client.post("/api/media/s1/delete", json={"whole_show": True})
    world.engine._parts = parts
    assert answer.status_code == 200, answer.text
    return answer.json()["message"]


def test_deleting_all_that_is_here_of_a_show_leaves_what_is_on_its_way(
    world, app_factory, authed_client
):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    coming = store.add_episode(world.conn, show, 2, 1, monitored=1)
    store.add_episode(world.conn, show, 3, 1, monitored=1, air_date_utc="2025-01-01T00:00:00Z")
    grab = state.begin_grab(
        world.conn, tracking_id="t1", kind="tv", title_id=show, release_title="Salt.Road.S02",
        origin="press", now=STAMP, episode_ids=[coming],
    )  # fmt: skip
    state.set_grab_state(world.conn, grab, "downloading", STAMP)
    world.conn.commit()

    said = _delete_all_here(world, app_factory, authed_client)

    assert said.endswith("Seasons 2 and 3 are still on their way and stay")
    assert state.get_grab(world.conn, grab)["state"] == "downloading"
    seasons = {s.number: s for s in world.engine.states([SHOW])[SHOW].seasons}
    assert (seasons[1].wanted, seasons[2].wanted, seasons[3].missing) == (False, True, 1)


@pytest.mark.parametrize(
    ("asker", "asked", "stays"),
    [("bea", None, True), ("bea", {3}, True), ("bea", {1}, False), (None, None, False)],
    ids=["all-of-it", "that-season", "the-one-deleted", "nobody"],
)
def test_an_announced_season_stays_wanted_only_where_somebody_else_asked_for_it(
    world, app_factory, authed_client, asker, asked, stays
):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    store.add_episode(world.conn, show, 3, 1, monitored=1, air_date_utc="2027-01-01T00:00:00Z")
    world.conn.commit()
    if asker:
        insert_admin_user(world.conn, username=asker, role="viewer")
        requested.record_ask(world.conn, asker, "tv", 11, NOW, asked_for=asked and frozenset(asked))

    said = _delete_all_here(world, app_factory, authed_client)

    assert _third(world).wanted is stays
    assert ("Season 3 is still on its way and stays" in said) is stays


def test_a_season_somebody_asked_for_and_an_admin_switched_off_is_not_on_its_way(
    world, app_factory, authed_client
):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    store.add_episode(world.conn, show, 3, 1, monitored=1, air_date_utc="2025-01-01T00:00:00Z")
    world.conn.commit()
    insert_admin_user(world.conn, username="bea", role="viewer")
    requested.record_ask(world.conn, "bea", "tv", 11, NOW, asked_for=frozenset({3}))
    runner = SimpleNamespace(press=lambda *_a, **_k: True, waited_for=frozenset)
    world.engine._parts = replace(world.engine._parts, runner=runner)
    world.engine.set_wanted(SHOW, False, frozenset({3}))

    said = _delete_all_here(world, app_factory, authed_client)
    store.add_season(world.conn, show, 4, now=STAMP)

    assert "still on its way" not in said
    assert not any(s.wanted for s in world.engine.states([SHOW])[SHOW].seasons)


@pytest.mark.parametrize("since", ["asked-for", "in-the-library", "nothing"])
def test_a_show_that_would_stay_followed_is_not_deleted_on_the_promise_that_it_ends(
    world, app_factory, authed_client, since
):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    store.add_episode(world.conn, show, 3, 1, monitored=1, air_date_utc="2027-01-01T00:00:00Z")
    world.conn.commit()
    client = _admin(world, app_factory, authed_client)
    if since == "asked-for":
        insert_admin_user(world.conn, username="bea", role="viewer")
        requested.record_ask(world.conn, "bea", "tv", 11, NOW, asked_for=frozenset({3}))
    if since == "in-the-library":
        world.item("s2", [world.episode(show, 2, 1)], tmdb=11, season=2)
    parts = world.engine._parts
    world.engine._parts = replace(parts, connect=get_db)

    answer = client.post("/api/media/s1/delete", json={"whole_show": True, "ends_following": True})
    world.engine._parts = parts

    kept = world.conn.execute("SELECT 1 FROM media_items WHERE id = 's1'").fetchone()
    if since == "nothing":
        assert answer.status_code == 200, answer.text
        assert kept is None
    else:
        assert (answer.status_code, answer.json()["error"]) == (409, "plan_changed")
        assert kept is not None and _third(world).wanted


def _announced(world, tmdb: int = 11) -> int:
    """A followed show with a third season that has not aired."""
    show = world.show(tmdb, "Salt Road")
    store.add_episode(world.conn, show, 3, 1, monitored=1, air_date_utc="2027-01-01T00:00:00Z")
    return show


def _elsewhere(world, name: str) -> str:
    return world.write(world.tv / name / "Season 01" / "Salt Road S01E01.mkv", 100)


def test_a_show_the_engine_holds_in_another_folder_is_followed_no_more_and_keeps_its_files(world):
    show = _announced(world)
    other = world.episode(show, 1, 1)
    world.item("s1", [_elsewhere(world, "Elsewhere")], tmdb=11, season=1)

    press(world.conn, "s1", whole_show=True, ends_following=True)

    assert not _third(world).wanted
    assert Path(other).exists()
    assert [file.path for file in world.engine.files_of(SHOW)] == [other]


def test_another_show_whose_folder_holds_the_files_stays_followed(world):
    _announced(world, 22)
    world.item("s1", [_elsewhere(world, "Salt Road")], tmdb=11, season=1)

    press(world.conn, "s1", whole_show=True)

    key = TitleKey("tv", 22)
    assert [s.wanted for s in world.engine.states([key])[key].seasons] == [True]


def test_a_season_the_library_cannot_number_does_not_hold_up_the_promise(world):
    show = _announced(world)
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    insert_media_item(
        world.conn, id="unnumbered", title="Salt Road", media_type="tv_season", season_number=None,
        plex_rating_key="unnumbered", file_path=_elsewhere(world, "Elsewhere"),
        show_rating_key="show", file_size_bytes=100,
    )  # fmt: skip

    said = press(world.conn, "s1", whole_show=True, ends_following=True)

    assert not said.startswith("plan_changed"), said
    assert not _third(world).wanted


def test_a_promised_end_is_not_deleted_on_while_the_engine_cannot_say(world):
    show = _announced(world)
    path = world.episode(show, 1, 1)
    world.item("s1", [path], tmdb=11, season=1)

    with (
        patch.object(world.engine, "states", side_effect=EngineError("not answering")),
        pytest.raises(DeleteRefused) as refused,
    ):
        _confirm(world.conn, "s1", whole_show=True, ends_following=True)

    assert (refused.value.status, refused.value.error) == (502, "upstream_check_failed")
    assert Path(path).exists()


def _admin(world, app_factory, authed_client):
    """An admin signed in where a title's page is read and deleted from."""
    routers = (library_api.router, title_admin.router)
    return authed_client(app_factory(*routers, conn=world.conn), world.conn)


def _told(world, client) -> dict:
    """What the show's page tells an admin of what the engine holds of it."""
    # A page names its show by a numbered key.
    world.conn.execute(
        "UPDATE media_items SET show_rating_key = '500' WHERE media_type = 'tv_season'"
    )
    world.conn.commit()
    parts = world.engine._parts
    world.engine._parts = replace(parts, connect=get_db)
    answer = client.get("/api/watch/admin/title/show-500")
    world.engine._parts = parts
    assert answer.status_code == 200, answer.text
    return answer.json()["engine"]


@pytest.mark.parametrize(
    ("third", "stays", "here"),
    [("asked-for", [3], []), ("files-not-listed", [3], [3]), ("announced", [], [])],
)
def test_the_page_is_told_which_seasons_a_delete_of_all_here_would_leave(
    world, app_factory, authed_client, third, stays, here
):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    if third == "files-not-listed":
        world.episode(show, 3, 1)
    else:
        store.add_episode(world.conn, show, 3, 1, monitored=1, air_date_utc="2027-01-01T00:00:00Z")
    world.conn.commit()
    if third == "asked-for":
        insert_admin_user(world.conn, username="bea", role="viewer")
        requested.record_ask(world.conn, "bea", "tv", 11, NOW, asked_for=None)

    client = _admin(world, app_factory, authed_client)
    told = _told(world, client)
    said = _delete_all_here(world, app_factory, authed_client, client)

    assert (told["stays"], told["here"]) == (stays, here)
    assert ("Season 3 is still on its way and stays" in said) is bool(stays and not here)
    assert ("Season 3 is here already and stays" in said) is bool(here)


def test_the_page_is_told_which_seasons_have_more_to_come(world, app_factory, authed_client):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)  # all here
    world.item("s2", [world.episode(show, 2, 1)], tmdb=11, season=2)  # still airing
    store.add_episode(world.conn, show, 2, 2, monitored=1, air_date_utc="2027-01-01T00:00:00Z")
    store.add_season(world.conn, show, 3)  # announced, no episode listed yet
    store.add_episode(world.conn, show, 4, 1, monitored=1, air_date_utc="2025-01-01T00:00:00Z")
    store.add_episode(world.conn, show, 5, 1, monitored=0, air_date_utc="2025-01-01T00:00:00Z")
    store.add_season(world.conn, show, 6, False)  # switched off
    world.conn.commit()

    told = _told(world, _admin(world, app_factory, authed_client))

    more = {s["number"]: s["more"] for s in told["seasons"]}
    assert more == {1: False, 2: True, 3: True, 4: True, 5: False, 6: False}


def test_the_page_is_told_nothing_of_what_stays_where_the_engine_cannot_say(
    world, app_factory, authed_client, monkeypatch
):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    world.conn.commit()

    def broken():
        raise EngineError("no queue")

    monkeypatch.setattr(world.engine, "queue", broken)

    assert "stays" not in _told(world, _admin(world, app_factory, authed_client))


def test_a_show_of_one_season_deleted_as_a_whole_is_followed_no_more(world):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)

    press(world.conn, "s1", whole_show=True)
    store.add_season(world.conn, show, 3, now=STAMP)

    assert not _third(world).wanted


def test_nothing_is_deleted_from_a_disk_an_eviction_hangs_on_and_another_disk_goes_on(
    world, monkeypatch
):
    folders = {"1": {"path": str(world.films)}, "2": {"path": str(world.tv)}}
    insert_settings(world.conn, plex_libraries='["1", "2"]', disk_thresholds=json.dumps(folders))
    film = world.film("Glass Harbour", 1, "Glass Harbour (2020)", "film.mkv")
    series = world.show(11, "Salt Road")
    episode = world.episode(series, 1, 1)
    world.item("season", [episode], tmdb=11, season=1)
    monkeypatch.setattr(removing, "ANSWERS_WITHIN", 0.05)
    answers = threading.Event()
    with pytest.raises(removing.DiskHangs):
        removing.remove(
            lambda _: answers.wait(3), lambda *_: None, folders=[str(world.films)], rows=[]
        )

    try:
        said = press(world.conn, "Glass Harbour")
        press(world.conn, "season")
    finally:
        answers.set()

    assert "does not answer" in said
    assert Path(film).exists() and not Path(episode).exists()
    assert world.booked() == 1


# --- A slow disk ----------------------------------------------------------------------


@pytest.fixture
def slow_disk(world, monkeypatch):
    """A disk that gives no large file back until it is told to; what it was asked to remove."""
    gives, asked, real = threading.Event(), [], os.unlink

    def unlink(path, **kwargs):
        asked.append(path)
        assert gives.wait(20)
        real(path, **kwargs)

    monkeypatch.setattr(storage.os, "unlink", unlink)
    yield SimpleNamespace(gives=gives, asked=asked)
    gives.set()
    _freed()


def _freed() -> None:
    """Wait for what frees the space behind the answers."""
    for thread in threading.enumerate():
        if thread.name == "delete-aside":
            thread.join(20)


def test_a_season_is_gone_from_everywhere_at_the_answer_however_slow_its_disk(world, slow_disk):
    show = world.show(11, "Salt Road")
    paths = [world.episode(show, 1, n) for n in (1, 2, 3)]
    world.item("s1", paths, tmdb=11, season=1)

    assert "deleted" in press(world.conn, "s1")

    assert world.listed("s1") is None and world.booked() == 1 and world.held() == []
    assert not slow_disk.gives.is_set()

    slow_disk.gives.set()
    _freed()
    assert sorted(p.name for p in world.tv.rglob("*")) == ["keep.txt"]


def test_what_a_restart_left_put_aside_is_removed_by_the_next_sync_and_nothing_else(
    world, monkeypatch
):
    film = world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    other = world.film("lamp", 2, "Lamp (2021)", "Lamp.mkv")
    with monkeypatch.context() as stopped:
        stopped.setattr(aside, "free", lambda _conn: None)
        press(world.conn, "glass")
    held = [p for p in world.films.rglob("*") if p.is_file()]
    assert len(held) == 3 and not Path(film).exists()  # the space is not back yet

    reconcile_pending_delete_intents(world.conn)
    _freed()

    assert sorted(p.name for p in world.films.rglob("*") if p.is_file()) == ["Lamp.mkv", "keep.txt"]
    assert Path(other).exists() and world.listed("lamp") is not None


def test_what_was_put_aside_on_a_disk_that_went_away_is_removed_once_it_is_back(world, monkeypatch):
    world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    with monkeypatch.context() as stopped:
        stopped.setattr(aside, "free", lambda _conn: None)
        press(world.conn, "glass")
    away = world.films.with_name("away")
    world.films.rename(away)
    world.films.mkdir()

    reconcile_pending_delete_intents(world.conn)
    _freed()
    world.films.rmdir()
    away.rename(world.films)
    reconcile_pending_delete_intents(world.conn)
    _freed()

    assert [p.name for p in world.films.rglob("*") if p.is_file()] == ["keep.txt"]


def test_a_link_in_place_of_the_folder_files_are_put_aside_in_is_not_followed(world, tmp_path):
    film = world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    mine = tmp_path / "mine"
    precious = world.write(mine / "precious.mkv", 5)
    (world.films / ".mediaman-deleted").symlink_to(mine)

    press(world.conn, "glass")
    _freed()

    assert not Path(film).exists() and world.booked() == 1
    assert os.listdir(mine) == ["precious.mkv"] and Path(precious).exists()


def test_what_two_deletes_put_aside_on_one_slow_disk_all_goes(world, slow_disk):
    world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    world.film("lamp", 2, "Lamp (2021)", "Lamp.mkv")
    press(world.conn, "glass")
    _until(lambda: slow_disk.asked)
    press(world.conn, "lamp")

    slow_disk.gives.set()
    _freed()

    assert [p.name for p in world.films.rglob("*")] == ["keep.txt"]


def _until(true: Callable[[], object]) -> None:
    end = time.monotonic() + 5
    while not true() and time.monotonic() < end:
        time.sleep(0.01)
    assert true()


def test_a_sync_between_two_files_of_a_delete_leaves_none_of_them_behind(world, monkeypatch):
    show = world.show(11, "Salt Road")
    paths = [world.episode(show, 1, n) for n in (1, 2)]
    world.item("s1", paths, tmdb=11, season=1)
    real, synced = os.rename, []

    def rename(source, target, **kwargs):
        real(source, target, **kwargs)
        if not synced:
            synced.append(True)
            reconcile_pending_delete_intents(world.conn, started_before="2000")
            _freed()

    monkeypatch.setattr(storage.os, "rename", rename)

    press(world.conn, "s1")
    _freed()

    assert synced and [p.name for p in world.tv.rglob("*")] == ["keep.txt"]


def test_a_large_file_somebody_still_reads_stays_whole_for_them(world):
    size = 5 * 1024**3
    film = world.film("glass", 1, "Glass (2020)", "Glass.mkv", held=False)
    os.truncate(film, size)
    files = json.dumps([{"path": film, "size": size}])
    world.conn.execute("UPDATE media_items SET tracked_files = ?", (files,))
    world.conn.commit()

    with open(film, "rb") as reading:
        press(world.conn, "glass")
        _freed()

        assert [p.name for p in world.films.rglob("*")] == ["keep.txt"]
        assert os.fstat(reading.fileno()).st_size == size


def test_a_file_that_cannot_go_is_tried_once_a_look_and_holds_up_no_other(world, monkeypatch):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, n) for n in (1, 2, 3)], tmdb=11, season=1)
    real, asked, refused = os.unlink, [], []

    def unlink(path, **kwargs):
        asked.append(path)
        if not refused or path in refused:
            refused[:] = [path]
            raise OSError(5, "Input/output error")
        real(path, **kwargs)

    with monkeypatch.context() as broken:
        broken.setattr(storage.os, "unlink", unlink)
        press(world.conn, "s1")
        _freed()

        assert len(asked) == 3 and world.booked() == 1
        assert [p.name for p in world.tv.rglob("*") if p.is_file()].count("keep.txt") == 1
        assert sum(p.is_file() for p in world.tv.rglob("*")) == 2

    reconcile_pending_delete_intents(world.conn)
    _freed()
    assert [p.name for p in world.tv.rglob("*")] == ["keep.txt"]


def test_a_disk_that_renames_an_open_file_instead_of_removing_it_is_asked_once(world, monkeypatch):
    world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    asked = []

    def unlink(path, *, dir_fd=None):
        asked.append(path)
        if len(asked) < 50:
            os.rename(path, f".fuse_hidden{len(asked):08d}", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)

    monkeypatch.setattr(storage.os, "unlink", unlink)

    press(world.conn, "glass")
    _freed()

    notes = world.conn.execute("SELECT value FROM eviction_meta WHERE key LIKE 'removed:%'")
    assert len(asked) == 1
    assert [json.loads(value)["bytes"] for (value,) in notes] == [100]


def test_somebody_elses_file_in_the_folder_of_files_put_aside_stays(world):
    theirs = world.write(world.films / ".mediaman-deleted" / "notes.txt", 5)
    world.film("glass", 1, "Glass (2020)", "Glass.mkv")

    press(world.conn, "glass")
    _freed()

    assert [p.name for p in world.films.rglob("*") if p.is_file()] in (
        ["keep.txt", "notes.txt"],
        ["notes.txt", "keep.txt"],
    )
    assert Path(theirs).exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root may use every folder")
@pytest.mark.parametrize("mode", [0, 0o500], ids=["not read", "not written"])
def test_where_files_cannot_be_put_aside_they_are_removed_at_once(world, mode):
    kept = world.films / ".mediaman-deleted"
    kept.mkdir()
    film = world.film("glass", 1, "Glass (2020)", "Glass.mkv")
    kept.chmod(mode)
    try:
        assert "deleted" in press(world.conn, "glass").lower()
        assert not os.path.exists(film) and not os.path.exists(os.path.dirname(film))
        kept.chmod(0o700)
        assert os.listdir(kept) == []
    finally:
        if kept.exists():
            kept.chmod(0o700)
    _freed()
    assert world.booked() == 1


# --- Its folders ----------------------------------------------------------------------


@pytest.mark.parametrize("beside", [None, "Season 02/Salt Road S02E01.mkv", "poster.jpg"])
def test_a_shows_folder_goes_with_its_last_file_and_stays_with_anything_in_it(world, beside):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    if beside:
        world.write(world.tv / "Salt Road" / beside, 5)

    press(world.conn, "s1")

    assert world.booked() == 1
    assert (world.tv / "Salt Road").exists() == bool(beside)
    assert not (world.tv / "Salt Road" / "Season 01").exists()


@pytest.mark.parametrize("name", ["Season 01/Salt Road S01E01.mkv", "Salt Road S01E01.mkv"])
def test_the_librarys_own_folder_stays_though_nothing_is_left_in_it(world, monkeypatch, name):
    """The delete folder is the one above it, so only the library's setting tells it. No file can be
    put aside there, which would leave something in it."""
    monkeypatch.setattr(storage, "_put_aside", lambda _real, _folder: False)
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(world.tv.parent))
    insert_settings(world.conn, disk_thresholds=json.dumps({"1": {"path": str(world.tv)}}))
    episode = world.write(world.tv / name, 100)
    world.item("s1", [episode], tmdb=11, season=1)
    (world.tv / "keep.txt").unlink()

    press(world.conn, "s1")
    _freed()

    assert world.booked() == 1 and list(world.tv.iterdir()) == []


def test_a_kept_show_deleted_to_its_last_season_is_still_kept_under_a_new_key(world):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    store.add_episode(world.conn, show, 2, 1, monitored=1, air_date_utc="2027-01-01T00:00:00Z")
    world.conn.commit()
    press(world.conn, "s1", even_if_kept=_keep_show(world))

    world.item("s2", [world.episode(show, 2, 1)], tmdb=11, season=2)
    world.conn.execute("UPDATE media_items SET show_rating_key = 'anew' WHERE id = 's2'")
    carry_show_keeps(world.conn, [{"plex_rating_key": "s2", "show_rating_key": "anew"}], {"s2"})
    carry_film_keeps(world.conn)
    carry_stray_keeps(world.conn)

    assert is_show_kept_pure(world.conn, "anew")


@pytest.mark.parametrize("announced", [True, False])
def test_the_copy_of_another_library_holds_no_keep_on_a_show_that_is_gone(world, announced):
    show = world.show(11, "Salt Road")
    world.episode(show, 1, 1)
    world.item("s1", [_elsewhere(world, "Elsewhere")], tmdb=11, season=1)
    if announced:
        store.add_episode(world.conn, show, 2, 1, monitored=1, air_date_utc="2027-01-01T00:00:00Z")
    world.conn.commit()

    press(world.conn, "s1", even_if_kept=_keep_show(world))

    assert world.listed("s1") is None
    assert _show_kept(world) is announced


def test_a_delete_booked_later_stands_though_the_engine_cannot_say_what_of_the_show_is_left(world):
    show = world.show(11, "Salt Road")
    world.item("s1", [world.episode(show, 1, 1)], tmdb=11, season=1)
    read = _keep_show(world)
    with (
        patch.object(deletion, "_finalise_delete", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        _confirm(world.conn, "s1", even_if_kept=read)

    real = world.engine.title_for

    def once_booked(*args, **kwargs):
        if world.listed("s1") is None:
            raise EngineError("not answering")
        return real(*args, **kwargs)

    with (
        patch.object(world.engine, "title_for", side_effect=once_booked),
        patch.object(watch_catalog, "clear_library_index") as refreshed,
    ):
        reconcile_pending_delete_intents(
            world.conn, build_verify_gone(world.conn), delete_roots=world.roots
        )

    assert world.listed("s1") is None and _show_kept(world)
    refreshed.assert_called()


def test_a_film_kept_only_through_the_one_beside_it_stays_kept_when_that_one_goes(world):
    for name in ("Dusk", "Dawn"):
        world.item(name, [world.write(world.films / "Pair" / f"{name}.mkv", 100)])
    world.conn.execute("UPDATE media_items SET file_path = ?", (str(world.films / "Pair"),))
    insert_scheduled_action(
        world.conn, media_item_id="Dusk", action="protected_forever", token="kept-dusk"
    )
    world.conn.commit()
    read = {"Dusk": KeepsAsRead(fetch_keep(world.conn, "Dusk"), None)}

    press(world.conn, "Dusk", even_if_kept=read)

    assert world.listed("Dusk") is None
    assert is_protected(world.conn, "Dawn")
