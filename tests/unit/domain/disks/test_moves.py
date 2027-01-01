"""Moving a title between two disks, against a Plex over real folders."""

from __future__ import annotations

import errno
import json
import threading
from datetime import timedelta
from pathlib import Path

import pytest
import requests

from mediaman.domain.disks import moves, rules, trash
from mediaman.domain.engine.importing import plex_credits
from mediaman.domain.engine.library import places, store
from mediaman.domain.eviction.playing import PlayingNow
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
            self.disk(name, speed)
        conn.commit()
        self.fake.add_section("1", "movie", [self.top / "media/films", self.top / "archive/films"])
        self.fake.add_section("2", "show", [self.top / "media/tv", self.top / "archive/tv"])

    def disk(self, name, speed):
        path = self.top / name
        self.disks[name] = self.conn.execute(
            "INSERT INTO engine_disks (name, path, shared, state, speed, added_at)"
            " VALUES (?, ?, 1, 'in_use', ?, ?)",
            (name, str(path), speed, NOW),
        ).lastrowid
        for kind, folder, library in (("movie", "films", "1"), ("tv", "tv", "2")):
            (path / folder).mkdir(parents=True)
            (path / folder / ".mediaman-root").write_text("")
            root = store.add_root_folder(self.conn, kind, str(path / folder), NOW)
            self.conn.execute(
                "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = ? WHERE id = ?",
                (self.disks[name], library, root),
            )
            self.roots[name, kind] = root

    def path(self, disk, *parts):
        return self.top / disk / "/".join(parts)

    def film(self, *, name=FILM, tmdb=1, item="m1", added=NOW, disk="media"):
        file = self.path(disk, "films", name, f"{name}.mkv")
        file.parent.mkdir(parents=True)
        file.write_bytes(name.encode() * 100)
        movie = store.add_movie(
            self.conn,
            tmdb_id=tmdb,
            title=name,
            now=NOW,
            root_folder_id=self.roots[disk, "movie"],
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

    def noted(self):
        """The files Plex is to be asked about."""
        sql = "SELECT file FROM engine_plex_credits ORDER BY file"
        return [row[0] for row in self.conn.execute(sql)]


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

    move = rig.queue(("movie", movie, None))
    rig.run()

    assert rig.row(move)["state"] == "done"
    assert not rig.original().exists() and not subtitle.exists()
    assert rig.copy().exists() and rig.copy().with_suffix(".en.srt").read_text() == "words"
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
    assert rig.noted() == [str(rig.copy())]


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
    assert rig.noted() == [str(f) for f in moved]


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


def test_a_move_is_not_done_before_its_files_are_noted(rig, monkeypatch):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))

    def crash(*args):
        raise _Crash

    with monkeypatch.context() as patch:
        patch.setattr(plex_credits, "note", crash)
        with pytest.raises(_Crash):
            rig.run()
    assert rig.row(move)["state"] == "switched"

    rig.run()
    assert (rig.row(move)["state"], rig.noted()) == ("done", [str(rig.copy())])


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
    assert rig.noted() == []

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


@pytest.mark.parametrize(
    ("spare", "target"),
    [
        ({"flash": 300, "garage": 400, "archive": 5000}, "garage"),
        ({"flash": 100, "garage": 100, "passport": 300, "archive": 5000}, "passport"),
        ({"flash": 100, "garage": 100, "passport": 100, "archive": 1}, "archive"),
        ({"flash": 100, "garage": 120, "passport": 150, "archive": 0}, "garage"),
    ],
    ids=["the next fastest", "a slower one", "the slowest", "into what the next one keeps ready"],
)
def test_a_title_goes_to_the_fastest_slower_disk_that_keeps_room_for_new_ones(
    rig, monkeypatch, spare, target
):
    rig.disk("flash", 200)
    rig.disk("garage", 190)
    rig.disk("passport", 140)
    rig.film()
    gb = 1 << 30
    # A disk of 4000 GB keeps 200 GB ready.
    monkeypatch.setattr(moves, "_total", lambda folder: 4000 * gb)
    monkeypatch.setattr(
        moves,
        "_spare",
        lambda conn, folder, *_: spare.get(Path(folder).parent.name, 0) * gb,
    )

    move = moves.plan_for_speed(rig.conn)

    assert rig.row(move)["to_disk"] == rig.disks[target]


def _on_three_speeds(rig, monkeypatch, *, flash=0, archive=1 << 40):
    """A film on Media, which is low, and an older one on Flash, both to go down if they can."""
    rig.disk("flash", 200)
    rig.fake.add_section("1", "movie", [rig.top / d / "films" for d in rig.disks])
    spare = {"media": 0, "flash": flash, "archive": archive}
    monkeypatch.setattr(moves, "_total", lambda folder: 1 << 40)
    monkeypatch.setattr(moves, "_spare", lambda conn, folder, *_: spare[Path(folder).parent.name])
    film = rig.film(added="2024-01-01T00:00:00+00:00")
    older = rig.film(
        name="Paper Kite (1999)", tmdb=2, item="m2", added="2020-01-01T00:00:00+00:00", disk="flash"
    )
    return film, older


def _moved_first(rig):
    row = rig.row(moves.plan_for_speed(rig.conn))
    names = {disk: name for name, disk in rig.disks.items()}
    return row["title_id"], names[row["from_disk"]], names[row["to_disk"]]


def test_an_older_title_of_the_next_disk_moves_on_to_make_room_there(rig, monkeypatch):
    # Flash has room for the film, but only in what it keeps ready.
    _, older = _on_three_speeds(rig, monkeypatch, flash=100 << 30)

    assert _moved_first(rig) == (older, "flash", "archive")


def _newer(rig, monkeypatch, older):
    rig.conn.execute("UPDATE media_items SET added_at = ? WHERE id = 'm2'", (NOW,))


def _held(rig, monkeypatch, older):
    rig.conn.execute(
        "INSERT INTO delete_intents (media_item_id, target_id, started_at) VALUES ('m2', 't', ?)",
        (NOW,),
    )


def _watched(rig, monkeypatch, older):
    playing = PlayingNow(frozenset({"m2"}), frozenset(), readable=True)
    monkeypatch.setattr(moves, "playing_now", lambda *_: playing)


def _failed(rig, monkeypatch, older):
    move = moves.queue(
        rig.conn, ("movie", older, None), rig.disks["flash"], rig.disks["archive"], "asked"
    )
    rig.conn.execute(
        "UPDATE engine_moves SET state = 'failed', error = 'unlisted' WHERE id = ?", (move,)
    )


def _in_two_copies(rig, monkeypatch, older):
    place = rig.conn.execute("SELECT file_id FROM engine_movies WHERE id = ?", (older,)).fetchone()
    rig.conn.execute(
        "INSERT INTO engine_parted_files (kind, slot_id, file_id, parted_at, why)"
        " VALUES ('movie', ?, ?, ?, 'again')",
        (older, place["file_id"], NOW),
    )


def _not_writable(rig, monkeypatch, older):
    monkeypatch.setattr(
        moves.presence, "unwritable", lambda conn: [str(rig.path("flash", "films"))]
    )


@pytest.mark.parametrize(
    "stays",
    [_newer, _held, _watched, _failed, _in_two_copies, _not_writable],
)
def test_a_title_goes_past_a_disk_where_none_may_move_on_for_it(rig, monkeypatch, stays):
    film, older = _on_three_speeds(rig, monkeypatch)
    stays(rig, monkeypatch, older)
    rig.conn.commit()

    assert _moved_first(rig) == (film, "media", "archive")


def test_no_title_moves_on_for_one_its_disk_does_not_take(rig, monkeypatch):
    _on_three_speeds(rig, monkeypatch)
    show = rig.show()
    rig.conn.execute("UPDATE media_items SET added_at = '2023-01-01' WHERE id = 's1'")
    rig.conn.execute(
        "UPDATE engine_root_folders SET plex_library_id = '3' WHERE id = ?",
        (rig.roots["flash", "tv"],),
    )
    rig.conn.commit()

    assert _moved_first(rig) == (show, "media", "archive")


def test_a_title_takes_the_room_that_is_kept_ready_once_nothing_can_move_on(rig, monkeypatch):
    film, _ = _on_three_speeds(rig, monkeypatch, flash=100 << 30, archive=0)

    assert _moved_first(rig) == (film, "media", "flash")


def test_an_older_title_moves_on_into_room_that_is_kept_ready(rig, monkeypatch):
    _, older = _on_three_speeds(rig, monkeypatch, archive=0)
    rig.disk("garage", 140)
    room = {"garage": 60 << 30}
    monkeypatch.setattr(
        moves, "_spare", lambda conn, folder, *_: room.get(Path(folder).parent.name, 0)
    )

    assert _moved_first(rig) == (older, "flash", "garage")


def test_no_title_moves_on_for_one_that_cannot_be_moved_itself(rig, monkeypatch):
    _on_three_speeds(rig, monkeypatch, flash=1 << 40)
    rig.path("media", "films", FILM, f"{FILM}.mkv").unlink()

    assert moves.plan_for_speed(rig.conn) is None


def test_no_title_moves_on_for_one_that_fits_nowhere_even_then(rig, monkeypatch):
    film, _ = _on_three_speeds(rig, monkeypatch, flash=1000, archive=5000)
    rig.conn.execute(
        "UPDATE engine_movie_files SET size_bytes = 20000"
        " WHERE id = (SELECT file_id FROM engine_movies WHERE id = ?)",
        (film,),
    )
    rig.conn.commit()
    asked = []
    monkeypatch.setattr(moves.claims, "held", lambda conn, *title: asked.append(title))

    assert moves.plan_for_speed(rig.conn) is None
    # With thousands of titles on full disks, asking about each takes many seconds.
    assert asked == []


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


def _full_home(rig, monkeypatch, **hard):
    """Media and Flash, which keep 100 bytes ready each, above the *hard* disks by their speed.
    What each disk has to spare, which a test may change."""
    monkeypatch.setattr(rules, "_FAST", 300)
    monkeypatch.setattr(moves, "_total", lambda folder: 400)
    rig.conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('eviction_mode', 'on', 'x')"
    )
    rig.disk("flash", 350)
    for name, speed in hard.items():
        rig.disk(name, speed)
    rig.fake.add_section("1", "movie", [rig.top / d / "films" for d in rig.disks])
    rig.conn.commit()
    spare = dict.fromkeys(rig.disks, 0)
    monkeypatch.setattr(moves, "_spare", lambda conn, folder, *_: spare[Path(folder).parent.name])
    return spare


def _sized(rig, movie, disk, size):
    """Make the film *size* bytes."""
    name = rig.conn.execute("SELECT title FROM engine_movies WHERE id = ?", (movie,)).fetchone()[0]
    rig.path(disk, "films", name, f"{name}.mkv").write_bytes(b"x" * size)
    rig.conn.execute(
        "UPDATE engine_movie_files SET size_bytes = ? WHERE movie_id = ?", (size, movie)
    )


def _eviction_off(rig, spare, monkeypatch):
    rig.conn.execute("UPDATE settings SET value = 'off' WHERE key = 'eviction_mode'")


def _moves_off(rig, spare, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_AUTO_MOVE", "off")


def _much_the_same_speed(rig, spare, monkeypatch):
    rig.conn.execute("UPDATE engine_disks SET speed = 500")


def _hard_disks(rig, spare, monkeypatch):
    rig.conn.execute("UPDATE engine_disks SET speed = speed / 2")


def _one_not_measured(rig, spare, monkeypatch):
    rig.conn.execute("UPDATE engine_disks SET speed = NULL WHERE name = 'archive'")


def _one_away(rig, spare, monkeypatch):
    rig.conn.execute("UPDATE engine_disks SET away_since = ? WHERE name = 'flash'", (NOW,))


def _one_failing(rig, spare, monkeypatch):
    rig.conn.execute("UPDATE engine_disks SET bad_since = ? WHERE name = 'flash'", (NOW,))


def _room_on_a_slower_disk(rig, spare, monkeypatch):
    spare["archive"] = 100


def _room_on_the_fastest(rig, spare, monkeypatch):
    spare["media"] = 100


@pytest.mark.parametrize(
    "why",
    [
        _eviction_off,
        _moves_off,
        _much_the_same_speed,
        _hard_disks,
        _one_not_measured,
        _one_away,
        _one_failing,
        _room_on_a_slower_disk,
        _room_on_the_fastest,
    ],
)
def test_no_title_is_to_go_for_a_move(rig, monkeypatch, why):
    spare = _full_home(rig, monkeypatch)
    rig.film()
    assert moves.waits_for_room(rig.conn)

    why(rig, spare, monkeypatch)
    rig.conn.commit()

    assert not moves.waits_for_room(rig.conn)


def test_once_the_hard_disks_are_full_a_film_goes_straight_to_the_one_with_room(rig, monkeypatch):
    spare = _full_home(rig, monkeypatch, garage=60)
    oldest = rig.film(added="2024-01-01T00:00:00+00:00", disk="archive")
    older = rig.film(name="Glass Hill", tmdb=2, item="m2", added="2025-01-01T00:00:00+00:00")
    _sized(rig, oldest, "archive", 20)
    _sized(rig, older, "media", 20)
    spare["garage"] = 30

    move = rig.row(moves.plan_for_speed(rig.conn))
    assert (move["title_id"], move["to_disk"]) == (older, rig.disks["garage"])


def test_a_film_is_to_go_for_an_older_one_only_once_no_newer_one_fits(rig, monkeypatch):
    spare = _full_home(rig, monkeypatch)
    older = rig.film(added="2024-01-01T00:00:00+00:00")
    newer = rig.film(name="Glass Hill", tmdb=2, item="m2", added="2025-01-01T00:00:00+00:00")
    _sized(rig, older, "media", 90)
    _sized(rig, newer, "media", 20)
    spare["archive"] = 30

    assert not moves.waits_for_room(rig.conn)
    assert rig.row(moves.plan_for_speed(rig.conn))["title_id"] == newer
    rig.conn.execute("DELETE FROM engine_moves")
    spare["archive"] = 10
    assert moves.plan_for_speed(rig.conn) is None and moves.waits_for_room(rig.conn)


@pytest.mark.parametrize(
    ("spare", "room"),
    [
        ({"media": 60, "flash": 100}, (200, 40, True)),
        ({"media": 100, "flash": 30}, (200, 70, False)),
        ({"media": 100, "flash": 130}, (200, 0, False)),
    ],
)
def test_the_room_the_fast_disks_keep_is_wanted_until_the_fastest_has_its_own(
    rig, monkeypatch, spare, room
):
    _full_home(rig, monkeypatch).update(spare)
    monkeypatch.setattr(moves, "free_enough", lambda keep_free: keep_free)

    assert moves.room_kept(rig.conn) == room


@pytest.mark.parametrize(
    ("spare", "held"),
    [
        (
            {"media": 0, "flash": 100, "archive": 5000},
            {"media": 0, "flash": 0, "archive": 100, "garage": 0},
        ),
        (
            {"media": 0, "flash": 100, "archive": 50, "garage": 30},
            {"media": 100, "flash": 100, "archive": 50, "garage": 30},
        ),
        (
            {"media": 100, "flash": 130, "archive": 40},
            {"media": 60, "flash": 60, "archive": 0, "garage": 0},
        ),
    ],
    ids=["a slower disk has plenty", "less than is lacking", "a little beyond"],
)
def test_an_upgrade_leaves_what_titles_would_go_for(rig, monkeypatch, spare, held):
    room = _full_home(rig, monkeypatch, garage=60)
    monkeypatch.setattr(moves, "free_enough", lambda keep_free: keep_free)
    room.update(spare)

    found = moves.held_back(rig.conn)

    assert found == {rig.disks[name]: left for name, left in held.items()}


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
    monkeypatch.setattr(moves, "files_in", lambda top: [waited.append(release.wait(20))][1:])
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


def _put(folder, *names):
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(name.encode() * 10)


def _under(folder):
    return sorted(str(f.relative_to(folder)) for f in folder.rglob("*") if f.is_file())


ARTWORK = ("poster.jpg", "fanart.jpg", "movie.nfo", "theme.mp3", ".actors/Ann Example.jpg")
SUBTITLES = (
    "Subs/English.srt",
    f"{FILM}.English.srt",
    f"{FILM}.eng.1.srt",
    f"{FILM}.en.srt",
    f"{FILM}.en.sup",
)


def _part_of_a_season(rig, number):
    """A season of the show with one episode, on Media, and the folder it is in."""
    series = rig.conn.execute("SELECT id FROM engine_series").fetchone()[0]
    file = rig.path("media", "tv", SHOW, f"Season {number}", f"{SHOW} S0{number}E01.mkv")
    _put(file.parent, file.name)
    store.add_season(rig.conn, series, number)
    episode = store.add_episode(rig.conn, series, number, 1)
    store.add_episode_file(rig.conn, episode, f"Season {number}/{file.name}", NOW, size_bytes=1)
    rig.fake.scan("2")
    key = rig.fake.item_of(file).key
    rig._item(
        f"s{number}", 9, "tv_season", "2", f"season-{number}", str(file.parent), file,
        season=number, episodes=[{"key": key, "number": 1, "path": str(file)}],
    )  # fmt: skip
    return file


def test_all_in_a_films_own_folder_goes_with_it(rig):
    movie = rig.film()
    folder = rig.original().parent
    _put(folder, *ARTWORK, *SUBTITLES)
    before = {name: (folder / name).read_bytes() for name in _under(folder)}
    # The system's own neither goes along nor keeps the folder.
    _put(folder, ".DS_Store", "Subs/Thumbs.db", "@eaDir/poster.jpg/THUMB.jpg")

    move = rig.queue(("movie", movie, None))
    rig.run()

    assert rig.row(move)["state"] == "done"
    there = rig.copy().parent
    assert {name: (there / name).read_bytes() for name in _under(there)} == before
    assert not folder.exists()


def test_from_a_folder_two_films_share_goes_what_carries_the_films_name(rig):
    movie = rig.film()
    folder = rig.original().parent
    other = store.add_movie(
        rig.conn,
        tmdb_id=5,
        title="Paper Kite",
        now=NOW,
        root_folder_id=rig.roots["media", "movie"],
        path=FILM,
    )
    stay = [
        f"{FILM} Returns.mkv",
        f"{FILM} Returns.en.srt",
        f"{FILM}.A longer story.srt",
        "Subs/English.srt",
        "poster.jpg",
    ]
    go = [
        f"{FILM}.mkv",
        f"{FILM}.English.srt",
        f"{FILM}.eng.1.srt",
        f"{FILM}.pt-BR.forced.srt",
        f"{FILM}.en.srt",
        f"{FILM}.en.sup",
        f"{FILM}-poster.jpg",
        f"{FILM}.nfo",
    ]
    _put(folder, *stay, *go[1:])
    store.add_movie_file(rig.conn, other, stay[0], NOW, size_bytes=1)

    move = rig.queue(("movie", movie, None))
    rig.run()

    assert rig.row(move)["state"] == "done"
    assert _under(rig.copy().parent) == sorted(go)
    assert _under(folder) == sorted(stay)


def test_a_shows_own_files_go_with_the_last_of_its_seasons(rig):
    series = rig.show()
    second = _part_of_a_season(rig, 2)
    show, first = second.parent.parent, second.parent.parent / "Season 1"
    _put(show, "poster.jpg", "theme.mp3")
    _put(first, "season01-poster.jpg", f"{SHOW} S01E01-thumb.jpg")

    rig.queue(("tv", series, 1))
    rig.run()

    there = rig.path("archive", "tv", SHOW)
    assert not first.exists() and (there / "Season 1/season01-poster.jpg").exists()
    assert (there / f"Season 1/{SHOW} S01E01-thumb.jpg").exists()
    assert _under(show) == [f"Season 2/{second.name}", "poster.jpg", "theme.mp3"]
    rig.queue(("tv", series, 2))
    rig.run()

    assert not show.exists()
    assert (there / "poster.jpg").exists() and (there / "theme.mp3").exists()


def test_a_season_leaves_alone_what_the_move_of_another_has_yet_to_delete(rig):
    """The season that is watched is on record on its new disk, and still lies on the old one."""
    series = rig.show()
    second = _part_of_a_season(rig, 2)
    watched = rig.path("media", "tv", SHOW, "Season 1", f"{SHOW} S01E01.mkv")
    first = rig.queue(("tv", series, 1))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(moves, "_delete_originals", lambda *args: None)
        rig.run()
    assert rig.row(first)["state"] == "switched"
    rig.sessions.append(PlexSession(rating_key=rig.fake.item_of(watched).key))

    other = rig.queue(("tv", series, 2))
    rig.run()

    assert (rig.row(first)["error"], rig.row(other)["state"]) == ("watching", "done")
    assert watched.exists() and not second.exists()


def test_a_cancelled_move_leaves_nothing_of_the_side_files_on_the_target(rig, monkeypatch):
    movie = rig.film()
    folder = rig.original().parent
    _put(folder, *ARTWORK, *SUBTITLES)
    before = _under(folder)
    move = rig.queue(("movie", movie, None))
    with monkeypatch.context() as patch:
        patch.setattr(moves, "_watched", lambda *args: True)
        rig.run()
    assert _under(rig.copy().parent) == before

    assert moves.cancel(rig.conn, move)
    rig.run()

    assert not rig.copy().parent.exists() and _under(folder) == before


def test_where_the_copy_becomes_the_film_its_side_files_stay_with_it(rig, monkeypatch):
    movie = rig.film()
    _put(rig.original().parent, *ARTWORK, *SUBTITLES)
    move = rig.queue(("movie", movie, None))
    with monkeypatch.context() as patch:
        patch.setattr(moves, "_watched", lambda *args: True)
        rig.run()
    rig.original().unlink()

    rig.run()

    assert rig.row(move)["state"] == "cancelled"
    assert rig.current_path() == [str(rig.copy())]
    assert _under(rig.copy().parent) == sorted([f"{FILM}.mkv", *ARTWORK, *SUBTITLES])


def _closed(rig, poster):
    poster.chmod(0)


def _place_taken(rig, poster):
    _put(rig.copy().parent, "other")
    (rig.copy().parent / "other").rename(rig.copy().parent / "poster.jpg")


def _a_link(rig, poster):
    poster.unlink()
    poster.symlink_to(rig.top)


@pytest.mark.parametrize(
    ("arrange", "why"),
    [(_closed, "permission"), (_place_taken, "target_exists"), (_a_link, "not_a_file")],
)
@pytest.mark.parametrize("late", [False, True])
def test_a_poster_that_cannot_be_copied_stays_and_the_film_moves(
    rig, monkeypatch, arrange, why, late
):
    movie = rig.film()
    poster = rig.original().parent / "poster.jpg"

    def put():
        _put(poster.parent, poster.name)
        arrange(rig, poster)

    if not late:
        put()
    move = rig.queue(("movie", movie, None))
    if late:
        with monkeypatch.context() as patch:
            patch.setattr(moves, "_watched", lambda *args: True)
            rig.run()
        put()
    rig.run()

    assert rig.row(move)["state"] == "done"
    assert rig.copy().exists() and not rig.original().exists()
    assert poster.is_symlink() or poster.exists()
    assert moves.unread_of(rig.conn, rig.disks["media"], NOW) == [
        (("movie", movie, None), {str(poster): why})
    ]


def test_a_subtitle_that_cannot_be_deleted_ends_the_move_all_the_same(rig):
    movie = rig.film()
    subs = rig.original().parent / "Subs"
    _put(subs, "English.srt")
    subs.chmod(0o555)

    move = rig.queue(("movie", movie, None))
    rig.run()
    left = moves.unread_of(rig.conn, rig.disks["media"], NOW)
    subs.chmod(0o755)

    assert rig.row(move)["state"] == "done" and not rig.original().exists()
    assert (rig.copy().parent / "Subs/English.srt").exists()
    assert left == [(("movie", movie, None), {str(subs / "English.srt"): "delete_failed"})]


def test_an_original_that_cannot_be_deleted_is_not_left_without_its_subtitles(rig):
    movie = rig.film()
    folder = rig.original().parent
    _put(folder, "Subs/English.srt")
    folder.chmod(0o555)

    move = rig.queue(("movie", movie, None))
    rig.run()
    folder.chmod(0o755)

    assert (rig.row(move)["state"], rig.row(move)["error"]) == ("switched", "delete_failed")
    assert rig.original().exists() and (folder / "Subs/English.srt").exists()


def test_a_subtitle_put_right_since_it_was_copied_is_not_lost(rig, monkeypatch):
    movie = rig.film()
    subtitle = rig.original().with_suffix(".en.srt")
    subtitle.write_text("wrods")
    move = rig.queue(("movie", movie, None))
    with monkeypatch.context() as patch:
        patch.setattr(moves, "_watched", lambda *args: True)
        rig.run()
    subtitle.write_text("words")

    rig.run()

    assert rig.row(move)["state"] == "done" and not rig.original().exists()
    assert subtitle.read_text() == "words"


def test_a_poster_that_was_left_keeps_no_film_from_being_moved_for_speed(rig, monkeypatch):
    movie = rig.film()
    files = [{"from": "/x/poster.jpg", "file_id": None, "made": False, "why": "permission"}]
    rig.conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, error, files,"
        " asked_at, updated_at) VALUES ('movie', ?, ?, ?, 'room', 'failed', 'unread', ?, ?, ?)",
        (movie, rig.disks["media"], rig.disks["archive"], json.dumps(files), NOW, NOW),
    )
    rig.conn.commit()

    assert _plan(rig, monkeypatch) is not None


def test_what_a_copy_that_was_cut_off_left_goes_once_the_move_is_cancelled(rig, monkeypatch):
    move = rig.queue(("movie", rig.film(), None))

    def killed(source, target, **kwargs):
        (rig.copy().parent / ".mediaman-part-abcd1234").write_bytes(b"half of it")
        raise KeyError("mediaman stopped")

    with monkeypatch.context() as patch:
        patch.setattr(moves, "copy_whole", killed)
        with pytest.raises(KeyError):
            rig.run()
    assert moves.cancel(rig.conn, move)

    rig.run()

    assert rig.row(move)["state"] == "cancelled"
    assert not rig.copy().parent.exists() and rig.original().exists()
