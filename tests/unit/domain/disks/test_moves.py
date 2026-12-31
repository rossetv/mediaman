"""Moving a title between two disks, against a Plex over real folders."""

from __future__ import annotations

import errno
import json
import threading
from datetime import timedelta
from pathlib import Path

import pytest
import requests

from mediaman.domain.disks import moves, trash
from mediaman.domain.engine.library import places, store
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.platform.db import write_transaction
from mediaman.platform.storage import disk_reads
from mediaman.shared.time import now_utc
from tests.helpers.factories import insert_media_item
from tests.helpers.fake_plex import SERVER, TOKEN, FakeMediaPlex

NOW = "2026-03-01T12:00:00+00:00"
FILM = "Night Ferry (2001)"
SHOW = "Orbit Seven"


class Rig:
    """Two disks, Media and Archive, a film library and a show library on both, all on Media."""

    def __init__(self, conn, tmp_path, monkeypatch):
        self.conn = conn
        self.top = tmp_path / "disks"
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(self.top))
        monkeypatch.setattr(moves, "_spare", lambda conn, folder, *_: 1 << 40)
        self.fake = FakeMediaPlex().install(monkeypatch)
        self.plex = PlexClient(SERVER, TOKEN)
        self.sessions: list[PlexSession] = []
        self.roots: dict[tuple[str, str], int] = {}
        self.disks: dict[str, int] = {}
        for name, speed in (("media", 500), ("archive", 100)):
            path = self.top / name
            self.disks[name] = conn.execute(
                "INSERT INTO engine_disks (name, path, shared, state, speed, added_at)"
                " VALUES (?, ?, 1, 'in_use', ?, ?)",
                (name, str(path), speed, NOW),
            ).lastrowid
            for kind, folder, library in (("movie", "films", "1"), ("tv", "tv", "2")):
                (path / folder).mkdir(parents=True)
                (path / folder / ".mediaman-root").write_text("")
                root = store.add_root_folder(conn, kind, str(path / folder), NOW)
                conn.execute(
                    "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = ? WHERE id = ?",
                    (self.disks[name], library, root),
                )
                self.roots[name, kind] = root
        conn.commit()
        self.fake.add_section("1", "movie", [self.top / "media/films", self.top / "archive/films"])
        self.fake.add_section("2", "show", [self.top / "media/tv", self.top / "archive/tv"])

    def path(self, disk, *parts):
        return self.top / disk / "/".join(parts)

    def film(self, *, name=FILM, tmdb=1, item="m1", added=NOW):
        file = self.path("media", "films", name, f"{name}.mkv")
        file.parent.mkdir(parents=True)
        file.write_bytes(name.encode() * 100)
        movie = store.add_movie(
            self.conn,
            tmdb_id=tmdb,
            title=name,
            now=NOW,
            root_folder_id=self.roots["media", "movie"],
            path=name,
        )
        store.add_movie_file(self.conn, movie, file.name, NOW, size_bytes=file.stat().st_size)
        self.fake.scan("1")
        key = self.fake.item_of(file).key
        self._item(item, tmdb, "movie", "1", key, str(file.parent), file, added=added)
        return movie

    def show(self):
        series = store.add_series(
            self.conn,
            tmdb_id=9,
            title=SHOW,
            now=NOW,
            root_folder_id=self.roots["media", "tv"],
            path=SHOW,
        )
        files = []
        for number in (1, 2):
            file = self.path("media", "tv", SHOW, "Season 1", f"{SHOW} S01E0{number}.mkv")
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(f"episode {number}".encode() * 100)
            episode = store.add_episode(self.conn, series, 1, number)
            store.add_episode_file(
                self.conn, episode, f"Season 1/{file.name}", NOW, size_bytes=file.stat().st_size
            )
            files.append(file)
        self.fake.scan("2")
        episodes = [
            {"key": self.fake.item_of(f).key, "number": n, "path": str(f)}
            for n, f in enumerate(files, 1)
        ]
        self._item(
            "s1", 9, "tv_season", "2", "season-key", str(files[0].parent), *files, season=1,
            episodes=episodes,
        )  # fmt: skip
        return series

    def _item(
        self, item, tmdb, media_type, library, key, folder, *files, added=NOW, season=None,
        episodes=None,
    ):  # fmt: skip
        movie = media_type == "movie"
        insert_media_item(
            self.conn,
            id=item,
            media_type=media_type,
            plex_library_id=int(library),
            plex_rating_key=key,
            season_number=season,
            file_path=str(files[0]) if movie else folder,
            added_at=added,
        )
        self.conn.execute(
            "UPDATE media_items SET tmdb_id = ?, tracked_files = ?, episode_keys = ? WHERE id = ?",
            (
                tmdb,
                json.dumps([{"path": str(f), "size": f.stat().st_size} for f in files]),
                None if episodes is None else json.dumps(episodes),
                item,
            ),
        )
        self.conn.commit()

    def queue(self, title, why="asked"):
        return moves.queue(self.conn, title, self.disks["media"], self.disks["archive"], why)

    def run(self):
        moves.run_one(
            self.conn, self.plex, stop=lambda: False, read_sessions=lambda: list(self.sessions)
        )

    def row(self, move_id):
        return self.conn.execute("SELECT * FROM engine_moves WHERE id = ?", (move_id,)).fetchone()

    def current_path(self, kind="movie"):
        table = "engine_movies" if kind == "movie" else "engine_episodes"
        return [
            places.file_path(self.conn, "movie" if kind == "movie" else "episode", row[0])
            for row in self.conn.execute(f"SELECT file_id FROM {table} ORDER BY id")
        ]

    def item(self, item="m1"):
        return self.conn.execute("SELECT * FROM media_items WHERE id = ?", (item,)).fetchone()

    def original(self):
        return self.path("media", "films", FILM, f"{FILM}.mkv")

    def copy(self):
        return self.path("archive", "films", FILM, f"{FILM}.mkv")


@pytest.fixture
def rig(conn, tmp_path, monkeypatch):
    return Rig(conn, tmp_path, monkeypatch)


def _later(monkeypatch, hours):
    at = now_utc() + timedelta(hours=hours)
    monkeypatch.setattr(moves, "now_utc", lambda: at)


def test_a_moved_film_is_the_same_title(rig):
    movie = rig.film()
    key = rig.fake.item_of(rig.original()).key
    rig.fake.items[key].view_offset = 4200
    added = rig.fake.items[key].added_at
    subtitle = rig.original().with_suffix(".en.srt")
    subtitle.write_text("words")
    (rig.original().parent / "notes.txt").write_text("mine")

    move = rig.queue(("movie", movie, None))
    rig.run()

    assert rig.row(move)["state"] == "done"
    assert not rig.original().exists() and not subtitle.exists()
    assert rig.copy().exists() and rig.copy().with_suffix(".en.srt").read_text() == "words"
    assert (rig.original().parent / "notes.txt").exists()
    item = rig.fake.items[key]
    assert (item.view_offset, item.added_at) == (4200, added)
    assert [m.file for m in item.media] == [str(rig.copy())]
    assert rig.current_path() == [str(rig.copy())]
    home = store.get_movie(rig.conn, movie)["root_folder_id"]
    assert home == rig.roots["archive", "movie"]
    assert rig.item()["file_path"] == str(rig.copy())
    assert json.loads(rig.item()["tracked_files"])[0]["path"] == str(rig.copy())
    assert not rig.fake.auto_empty
    due = json.loads(
        rig.conn.execute("SELECT value FROM engine_meta WHERE key = 'disks:trash:1'").fetchone()[0]
    )
    assert due["items"] == {key: str(rig.copy())}


def test_a_season_moves_with_each_episode_still_itself(rig):
    series = rig.show()
    keys = [rig.fake.item_of(rig.path("media", "tv", SHOW, "Season 1", f"{SHOW} S01E0{n}.mkv")).key
            for n in (1, 2)]  # fmt: skip

    move = rig.queue(("tv", series, 1))
    rig.run()

    assert rig.row(move)["state"] == "done"
    moved = [rig.path("archive", "tv", SHOW, "Season 1", f"{SHOW} S01E0{n}.mkv") for n in (1, 2)]
    assert [rig.fake.item_of(f).key for f in moved] == keys
    assert rig.current_path("tv") == [str(f) for f in moved]
    assert rig.item("s1")["file_path"] == str(moved[0].parent)
    assert [e["path"] for e in json.loads(rig.item("s1")["episode_keys"])] == [
        str(f) for f in moved
    ]
    assert not rig.path("media", "tv", SHOW).exists()
    assert rig.path("media", "tv").exists()


@pytest.mark.parametrize("who", ["somebody", "plex is silent"])
def test_the_original_stays_while_somebody_may_be_watching(rig, who):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.sessions = [PlexSession(rating_key=rig.fake.item_of(rig.original()).key)]

    def silent():
        raise OSError("no answer")

    read = (lambda: list(rig.sessions)) if who == "somebody" else silent
    moves.run_one(rig.conn, rig.plex, stop=lambda: False, read_sessions=read)

    assert (rig.row(move)["state"], rig.row(move)["error"]) == ("copied", "watching")
    assert rig.original().exists()
    assert rig.current_path() == [str(rig.original())]

    rig.sessions = []
    rig.run()
    assert rig.row(move)["state"] == "done"


def test_somebody_who_starts_after_the_switch_holds_the_deletion(rig, monkeypatch):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    watched = iter([False, True])
    monkeypatch.setattr(moves, "_watched", lambda *args: next(watched))

    rig.run()

    assert rig.row(move)["state"] == "switched"
    assert rig.original().exists()


class _Crash(Exception):
    pass


@pytest.mark.parametrize("cut", range(1, 40))
def test_a_move_cut_off_after_any_stored_step_goes_on(rig, monkeypatch, cut):
    movie = rig.film()
    rig.original().with_suffix(".en.srt").write_text("words")
    move = rig.queue(("movie", movie, None))
    left = [cut]
    for name in ("_set", "_step"):
        real = getattr(moves, name)

        def cutting(*args, real=real, **kwargs):
            done = real(*args, **kwargs)
            left[0] -= 1
            if left[0] == 0:
                raise _Crash
            return done

        monkeypatch.setattr(moves, name, cutting)

    try:
        rig.run()
    except _Crash:
        # Wherever it stands, the title's record points at a whole file that is there.
        assert Path(rig.current_path()[0]).read_bytes() == FILM.encode() * 100
        rig.run()
    else:
        if left[0] > 0:
            return

    assert rig.row(move)["state"] == "done"
    assert not rig.original().exists()
    assert rig.copy().with_suffix(".en.srt").read_text() == "words"
    assert rig.current_path() == [str(rig.copy())]


def test_a_film_matched_by_hand_is_joined_before_the_original_goes(rig):
    movie = rig.film()
    key = rig.fake.item_of(rig.original()).key
    rig.fake.items[key].by_hand = True
    rig.fake.items[key].view_offset = 99

    move = rig.queue(("movie", movie, None))
    rig.run()

    assert rig.row(move)["state"] == "done"
    assert list(rig.fake.items) == [key]
    assert rig.fake.items[key].view_offset == 99


def test_a_copy_that_cannot_be_joined_goes_and_is_not_tried_by_itself_again(rig, monkeypatch):
    movie = rig.film()
    key = rig.fake.item_of(rig.original()).key
    rig.fake.items[key].by_hand = True
    monkeypatch.setattr(rig.fake, "join", lambda original, new: None)

    move = rig.queue(("movie", movie, None))
    rig.run()

    assert (rig.row(move)["state"], rig.row(move)["error"]) == ("failed", "other_item")
    assert rig.original().exists() and not rig.copy().parent.exists()
    assert key in rig.fake.items
    assert rig.queue(("movie", movie, None), why="emptying") is None
    assert moves.plan_for_speed(rig.conn) is None
    assert rig.queue(("movie", movie, None), why="asked") is not None


def test_nothing_is_copied_while_plex_would_drop_the_title(rig, monkeypatch):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    monkeypatch.setattr(PlexClient, "trash_stays", lambda self: False)

    rig.run()

    assert rig.row(move)["state"] == "queued"
    assert not rig.copy().exists()


def _to_copied(rig, monkeypatch):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    with monkeypatch.context() as patch:
        patch.setattr(moves, "_watched", lambda *args: True)
        rig.run()
    assert rig.row(move)["state"] == "copied"
    return movie, move


def _to_switched(rig, monkeypatch):
    movie, move = _to_copied(rig, monkeypatch)
    with write_transaction(rig.conn):
        assert moves.switch(rig.conn, move)
    assert rig.current_path() == [str(rig.copy())]
    return movie, move


def _away(rig, disk, **state):
    values = state or {"away_since": NOW}
    for column, value in values.items():
        rig.conn.execute(
            f"UPDATE engine_disks SET {column} = ? WHERE id = ?", (value, rig.disks[disk])
        )
    rig.conn.commit()


def test_a_copy_whose_disk_goes_away_gives_the_title_back(rig, monkeypatch):
    movie, move = _to_switched(rig, monkeypatch)
    _away(rig, "archive")

    rig.run()

    assert rig.row(move)["state"] == "copied"
    assert rig.original().exists()
    assert rig.current_path() == [str(rig.original())]
    assert store.get_movie(rig.conn, movie)["root_folder_id"] == rig.roots["media", "movie"]
    assert rig.item()["file_path"] == str(rig.original())


@pytest.mark.parametrize("state", [{"state": "gone"}, {"away_since": NOW}])
def test_the_deletion_waits_for_a_source_that_is_not_there(rig, monkeypatch, state):
    _, move = _to_switched(rig, monkeypatch)
    _away(rig, "media", **state)

    rig.run()

    assert rig.row(move)["state"] == "switched"
    assert rig.original().exists() and rig.copy().exists()


def test_a_subtitle_that_came_after_the_copy_goes_along(rig, monkeypatch):
    _, move = _to_copied(rig, monkeypatch)
    rig.original().with_suffix(".de.srt").write_text("spaeter")

    rig.run()

    assert rig.row(move)["state"] == "done"
    assert rig.copy().with_suffix(".de.srt").read_text() == "spaeter"
    assert not rig.original().with_suffix(".de.srt").exists()


def test_an_original_that_was_replaced_since_it_was_copied_stays(rig, monkeypatch):
    _, move = _to_copied(rig, monkeypatch)
    size = rig.original().stat().st_size
    rig.original().write_bytes(b"x" * size)

    rig.run()

    assert (rig.row(move)["state"], rig.row(move)["error"]) == ("failed", "file_changed")
    assert rig.original().read_bytes() == b"x" * size
    assert rig.current_path() == [str(rig.original())]
    assert not rig.copy().exists()


def test_a_copy_plex_never_lists_goes_and_is_not_made_again(rig, monkeypatch):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    with monkeypatch.context() as patch:
        patch.setattr(FakeMediaPlex, "scan", lambda self, key, path=None: None)
        rig.run()
        assert (rig.row(move)["state"], rig.copy().exists()) == ("copied", True)
        _later(patch, 25)
        rig.run()
    assert (rig.row(move)["state"], rig.row(move)["error"]) == ("failed", "unlisted")
    assert rig.original().exists() and not rig.copy().exists()

    _later(monkeypatch, 50)
    rig.run()
    assert rig.row(move)["state"] == "failed" and not rig.copy().exists()


def test_cancelling_removes_only_what_the_move_wrote(rig, monkeypatch):
    movie = rig.film()
    rig.original().with_suffix(".en.srt").write_text("words")
    rig.copy().parent.mkdir()
    rig.copy().with_suffix(".en.srt").write_text("words")
    move = rig.queue(("movie", movie, None))
    with monkeypatch.context() as patch:
        patch.setattr(moves, "_watched", lambda *args: True)
        rig.run()

    assert moves.cancel(rig.conn, move)
    rig.run()

    assert not rig.copy().exists()
    assert rig.copy().with_suffix(".en.srt").exists()
    assert rig.original().exists()
    assert [m.file for m in rig.fake.item_of(rig.original()).media] == [str(rig.original())]


def test_another_file_where_the_copy_is_to_go_is_left(rig):
    movie = rig.film()
    rig.copy().parent.mkdir()
    rig.copy().write_bytes(b"somebody else's")

    move = rig.queue(("movie", movie, None))
    rig.run()

    assert (rig.row(move)["state"], rig.row(move)["error"]) == ("failed", "target_exists")
    assert rig.copy().read_bytes() == b"somebody else's"
    assert rig.original().exists()


def test_an_extra_in_a_folder_two_films_share_goes_with_neither(rig):
    movie = rig.film()
    rig.original().with_name("extra.mkv").write_bytes(b"x")
    other = rig.original().with_name("other.mkv")
    other.write_bytes(b"y")
    second = store.add_movie(
        rig.conn,
        tmdb_id=5,
        title="Paper Kite",
        now=NOW,
        root_folder_id=rig.roots["media", "movie"],
        path=FILM,
    )
    store.add_movie_file(rig.conn, second, other.name, NOW, size_bytes=1)

    move = rig.queue(("movie", movie, None))

    files = [f["from"] for f in json.loads(rig.row(move)["files"])]
    assert files == [str(rig.original())]


def test_a_title_that_is_held_waits(rig):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.conn.execute(
        "INSERT INTO delete_intents (media_item_id, target_id, started_at) VALUES ('m1', 't', ?)",
        (NOW,),
    )
    rig.conn.commit()

    rig.run()

    assert rig.row(move)["state"] == "queued"
    assert not rig.copy().exists()


def _plan(rig, monkeypatch, *, spare_on_media=0):
    monkeypatch.setattr(
        moves, "_spare", lambda conn, folder, *_: spare_on_media if "/media/" in folder else 1 << 40
    )
    monkeypatch.setattr(moves, "_total", lambda folder: 1 << 40)
    return moves.plan_for_speed(rig.conn)


@pytest.mark.parametrize(
    ("error", "again"),
    [
        ("other_item", False),
        ("delete_failed", False),
        ("no_leave", True),
        ("unread", False),
        ("unlisted", False),
        ("target_exists", False),
        ("copy_failed", True),
    ],
)
def test_a_title_that_would_only_be_copied_in_vain_again_is_not_moved_for_speed(
    rig, monkeypatch, error, again
):
    move = rig.queue(("movie", rig.film(), None))
    rig.conn.execute(
        "UPDATE engine_moves SET state = 'failed', error = ?, updated_at = ? WHERE id = ?",
        (error, NOW, move),
    )
    rig.conn.commit()

    assert (_plan(rig, monkeypatch) is not None) is again


def test_the_longest_untouched_title_leaves_a_fastest_disk_that_runs_low(rig, monkeypatch):
    rig.film()
    old = rig.film(name="Paper Kite (1999)", tmdb=2, item="m2", added="2020-01-01T00:00:00+00:00")

    move = _plan(rig, monkeypatch)

    row = rig.row(move)
    assert (row["title_id"], row["why"], row["to_disk"]) == (old, "room", rig.disks["archive"])
    assert _plan(rig, monkeypatch) is None


@pytest.mark.parametrize("why", ["held off", "room left", "one speed"])
def test_nothing_is_moved_for_speed_without_a_reason(rig, monkeypatch, why):
    rig.film()
    spare = 0
    if why == "held off":
        monkeypatch.setenv("MEDIAMAN_AUTO_MOVE", "off")
    elif why == "room left":
        spare = 1 << 39
    else:
        rig.conn.execute("UPDATE engine_disks SET speed = 100")
        rig.conn.commit()

    assert _plan(rig, monkeypatch, spare_on_media=spare) is None


def test_the_trash_waits_for_nothing_after_a_move(rig):
    movie = rig.film()
    rig.queue(("movie", movie, None))
    rig.run()

    trash.look(rig.conn, rig.plex)

    assert (
        rig.conn.execute("SELECT 1 FROM engine_meta WHERE key = 'disks:trash:1'").fetchone() is None
    )


def test_a_file_the_disk_cannot_say_anything_of_is_the_sources_fault(rig, monkeypatch):
    movie = rig.film()
    real = moves.file_stamp

    def unreadable(path):
        if path == str(rig.original()):
            raise OSError(errno.EIO, "Input/output error")
        return real(path)

    monkeypatch.setattr(moves, "file_stamp", unreadable)
    move = rig.queue(("movie", movie, None))
    rig.run()

    assert (rig.row(move)["state"], rig.row(move)["error"]) == ("failed", "unread")
    assert rig.original().exists()


def test_the_day_plex_has_to_list_a_copy_begins_once_it_answers_again(rig, monkeypatch):
    films = [rig.film(), rig.film(name="Paper Kite (1999)", tmdb=2, item="m2")]
    waiting = [rig.queue(("movie", film, None)) for film in films]
    monkeypatch.setattr(FakeMediaPlex, "scan", lambda self, key, path=None: None)
    rig.run()
    assert [rig.row(move)["state"] for move in waiting] == ["copied", "copied"]

    def silent(*args):
        raise requests.ConnectionError("no answer")

    with monkeypatch.context() as patch:
        patch.setattr(moves, "_plex_has_the_copy", silent)
        _later(patch, 25)
        rig.run()
    _later(monkeypatch, 26)
    rig.run()

    for move in waiting:
        assert (rig.row(move)["state"], rig.row(move)["error"]) == ("copied", "waiting_for_plex")


def test_moves_that_ended_months_ago_are_dropped_unless_they_still_owe_something(rig):
    movie = rig.film()
    ids = []
    for state, error, made, when in (
        ("done", None, False, "2020-01-01"),
        ("cancelled", None, False, "2020-01-01"),
        ("cancelled", None, True, "2020-01-01"),
        ("failed", "permission", False, "2020-01-01"),
        ("failed", "permission", True, "2020-01-01"),
        ("failed", "other_item", False, "2020-01-01"),
        ("done", None, False, now_utc().isoformat()),
    ):
        move = rig.queue(("movie", movie, None))
        rig.conn.execute(
            "UPDATE engine_moves SET state = ?, error = ?, updated_at = ?,"
            " files = json_set(files, '$[0].made', json(?)) WHERE id = ?",
            (state, error, when, "true" if made else "false", move),
        )
        ids.append(move)
    rig.conn.commit()

    moves.run_one(rig.conn, None, stop=lambda: False, read_sessions=list)

    assert [rig.row(move) is not None for move in ids] == [
        False, False, True, False, True, True, True,
    ]  # fmt: skip


def test_no_title_is_tried_on_a_disk_mediaman_may_not_write_to(rig, monkeypatch):
    rig.film()
    films = rig.path("archive", "films")
    films.chmod(0o555)
    try:
        assert _plan(rig, monkeypatch) is None
    finally:
        films.chmod(0o755)
    assert _plan(rig, monkeypatch) is not None


def test_a_disk_that_hangs_as_a_move_is_planned_holds_nothing_up(rig, monkeypatch):
    rig.film()
    release = threading.Event()
    waited: list[bool] = []
    monkeypatch.setattr(moves, "_sidecars", lambda video: [waited.append(release.wait(20))][1:])
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.5)

    try:
        assert _plan(rig, monkeypatch) is None
        # It came back without the disk's answer.
        assert waited == []
    finally:
        release.set()


@pytest.mark.parametrize("importing", [False, True])
def test_what_a_copy_that_was_cut_off_left_goes_as_the_move_goes_on(rig, monkeypatch, importing):
    move = rig.queue(("movie", rig.film(), None))
    with monkeypatch.context() as patch:
        patch.setattr(moves, "_copy", lambda *args: None)
        rig.run()
    assert rig.row(move)["state"] == "copying"
    part = rig.copy().parent / ".mediaman-part-abcd1234"
    part.parent.mkdir()
    part.write_bytes(b"half of it")
    if importing:
        # It may be the copy that is being written for the import.
        rig.conn.execute(
            "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state,"
            " state_since, created_at, updated_at) VALUES ('t', 'movie', 99, 'r', 'press',"
            " 'importing', 'x', 'x', 'x')"
        )
        rig.conn.commit()

    rig.run()

    assert rig.row(move)["state"] == "done"
    assert part.exists() is importing
