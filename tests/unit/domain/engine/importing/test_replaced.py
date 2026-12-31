"""What becomes of a file on disk once a new one has taken its place."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest
import requests

from mediaman.domain.engine import adopt_plex, state
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.importing import run
from mediaman.domain.engine.importing.plex_scan import PlexScanner
from mediaman.domain.engine.importing.run import Importer, Result
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import actions
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.shared.time import parse_iso_utc
from tests.helpers.factories import insert_media_item
from tests.helpers.fake_plex import SERVER, TOKEN, FakeMediaPlex
from tests.helpers.import_steps import begin_step

NOW = "2026-01-01T12:00:00+00:00"
LATER = "2026-01-02T12:00:00+00:00"
RELEASE = "Example.Film.2020.1080p.WEB-DL-GRP"


class _Film:
    """A film in the library as ``old.mkv``, and a new copy of it recorded beside that."""

    def __init__(self, conn, tmp_path):
        self.conn, self.root = conn, tmp_path / "movies"
        self.folder = self.root / "Example Film (2020)"
        root = store.add_root_folder(conn, "movie", str(self.root), NOW)
        self.id = self.film(9, "Example Film", root)
        self.root_id = root
        self.old = self.write("old.mkv", b"old film")
        self.old_id = store.add_movie_file(conn, self.id, "old.mkv", NOW, size_bytes=8)
        self.new, self.new_id = self.replace("new.mkv", b"the new film", self.old_id)

    def film(self, tmdb_id, title, root):
        return store.add_movie(
            self.conn, tmdb_id=tmdb_id, title=title, year=2020, now=NOW, root_folder_id=root,
            path=f"{title} (2020)",
        )  # fmt: skip

    def write(self, name, body):
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / name).write_bytes(body)
        return self.folder / name

    def replace(self, name, body, old_id):
        """Another copy comes in, as an import that is over leaves it before anything is deleted."""
        grab = state.begin_grab(
            self.conn, tracking_id=name, kind="movie", title_id=self.id, movie_id=self.id,
            release_title=RELEASE, origin="press", now=NOW,
        )  # fmt: skip
        for to in ("completed", "importing", "imported"):
            state.set_grab_state(self.conn, grab, to, NOW)
        path = self.write(name, body)
        file_id = store.record_movie_file(
            self.conn, self.id, name, NOW, old=[old_id], size_bytes=len(body),
            imported_from_grab_id=grab,
        )  # fmt: skip
        return path, file_id

    def at(self, name):
        """The row of the old file says it is at *name*."""
        self.conn.execute(
            "UPDATE engine_movie_files SET relative_path = ? WHERE id = ?", (name, self.old_id)
        )
        self.conn.commit()

    def row(self, file_id=None):
        return store.get_movie_file(self.conn, file_id or self.old_id)

    def tidy(self, plays=False, **parts):
        """One tidy, a day later; *plays* is whether someone watches the film, None where Plex
        does not say."""
        on = frozenset({"f1"} if plays else ())
        importer = Importer(
            lambda: self.conn,
            clock=lambda: NOW,
            playing=lambda _conn: PlayingNow(on, frozenset(), plays is not None, on),
            **parts,
        )
        importer._watching._began = parse_iso_utc("2025-12-31T12:00:00+00:00")
        importer.sweep_leftovers()


@pytest.fixture
def film(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    return _Film(conn, tmp_path)


def test_a_replaced_file_goes_with_its_row_and_the_new_one_stays(film):
    film.tidy()
    assert not film.old.exists() and film.row() is None
    assert film.new.read_bytes() == b"the new film"


@pytest.mark.parametrize("known_as", ["its path", "a linked folder", "another case", "a hard link"])
def test_the_file_a_title_has_now_is_never_deleted_whatever_the_old_row_calls_it(film, known_as):
    if known_as == "its path":
        film.at("new.mkv")
    elif known_as == "a linked folder":
        (film.folder / "linked").symlink_to(film.folder)
        film.at("linked/new.mkv")
    elif known_as == "another case":
        if not (film.folder / "NEW.mkv").exists():
            pytest.skip("needs a filesystem that ignores letter case")
        film.at("NEW.mkv")
    else:
        film.old.unlink()
        os.link(film.new, film.old)
    before = sorted(film.folder.iterdir())

    film.tidy()

    assert film.new.read_bytes() == b"the new film" and sorted(film.folder.iterdir()) == before
    assert film.row(film.new_id) is not None


@pytest.mark.parametrize("name", ["the same", "another"])
def test_a_file_another_title_has_too_stays(film, name):
    folder = film.root / "Other Film (2020)"
    folder.mkdir()
    theirs = folder / ("old.mkv" if name == "the same" else "theirs.mkv")
    if name == "the same":
        folder.rmdir()
        folder.symlink_to(film.folder)
    else:
        os.link(film.old, theirs)
    other = film.film(10, "Other Film", film.root_id)
    store.add_movie_file(film.conn, other, theirs.name, NOW, size_bytes=8)

    film.tidy()

    assert film.old.exists() and theirs.exists()


@pytest.mark.parametrize(
    "why",
    [
        "someone watches it",
        "Plex does not say",
        "the new one is gone",
        "the new one is cut short",
        "the disk is away",
        "outside the delete folders",
        "a file is put at its name",
    ],
)
def test_a_replaced_file_waits_while_it_may_not_go_and_goes_once_it_may(
    film, tmp_path, monkeypatch, why
):
    insert_media_item(film.conn, id="f1", media_type="movie", file_path=str(film.old))
    plays, away = False, tmp_path / "away"
    if why in ("someone watches it", "Plex does not say"):
        plays = True if why == "someone watches it" else None
    elif why == "the new one is gone":
        film.new.rename(away)
    elif why == "the new one is cut short":
        film.new.write_bytes(b"the new")
    elif why == "the disk is away":
        film.root.rename(away)
        film.root.mkdir()
    elif why == "outside the delete folders":
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path / "elsewhere"))
    else:
        grab = film.row(film.new_id)["imported_from_grab_id"]
        step = begin_step(film.conn, grab, "/in/x.mkv", NOW, target_path=str(film.old))

    film.tidy(plays)

    there = away / film.folder.name / "old.mkv" if why == "the disk is away" else film.old
    assert there.read_bytes() == b"old film" and film.row()["replaced_by"] == film.new_id
    # So that nothing moves its folder, or takes it for a file of its own.
    assert adopt_plex.being_imported(film.conn, "movie", film.id)

    if why == "the new one is gone":
        away.rename(film.new)
    elif why == "the new one is cut short":
        film.new.write_bytes(b"the new film")
    elif why == "the disk is away":
        film.root.rmdir()
        away.rename(film.root)
    elif why == "outside the delete folders":
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    elif why == "a file is put at its name":
        state.advance_import_step(film.conn, step, "failed", NOW)
    film.tidy()
    assert not film.old.exists() and film.row() is None
    assert not adopt_plex.being_imported(film.conn, "movie", film.id)


def test_a_replaced_file_stays_while_the_new_one_is_of_another_size_whatever_its_header_says(film):
    whole = b"\x1a\x45\xdf\xa3\x84mkv!\x18\x53\x80\x67\x01" + (300).to_bytes(7, "big") + b"\0" * 300
    film.new.write_bytes(whole)
    film.tidy(read=lambda _path: 3000.0)
    assert film.old.exists() and film.row()["replaced_by"] == film.new_id


def test_a_file_that_is_the_titles_again_waits_to_be_deleted_no_more(film):
    film.conn.execute("UPDATE engine_movies SET file_id = ?", (film.old_id,))
    film.conn.commit()
    film.tidy()
    assert film.old.exists() and film.row()["replaced_by"] is None


def test_an_old_file_goes_though_its_title_was_evicted_while_it_waited(film):
    film.new.unlink()
    forgotten = actions.forget_files(
        film.conn, TitleKey("movie", 9), gone=[str(film.new)], now=parse_iso_utc(LATER)
    )
    assert [Path(f.path) for f in forgotten] == [film.new]
    assert film.old.exists() and film.row() is not None

    film.tidy()

    assert not film.old.exists() and film.row() is None


def test_a_file_replaced_twice_gives_its_subtitles_to_the_one_that_stays(film):
    film.write("old.en.srt", b"english")
    newest, _ = film.replace("newest.mkv", b"the newest film", film.new_id)

    film.tidy()

    assert {p.name for p in film.folder.iterdir()} == {"newest.mkv", "newest.en.srt"}
    assert newest.read_bytes() == b"the newest film"
    rows = film.conn.execute("SELECT COUNT(*) FROM engine_movie_files").fetchone()
    assert rows[0] == 1


def test_a_copy_of_the_same_name_comes_in_while_the_one_before_still_waits(
    film, tmp_path, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path / "elsewhere"))
    importer = Importer(lambda: film.conn, clock=lambda: NOW, read=lambda _p: 3000.0)
    for n in (1, 2, 3):
        job = film.root / ".mediaman-incoming" / "mm-movies" / f"job{n}"
        job.mkdir(parents=True)
        (job / f"{RELEASE}.mkv").write_bytes(b"copy %d" % n)
        grab = state.begin_grab(
            film.conn, tracking_id=f"trk-{n}", kind="movie", title_id=film.id, movie_id=film.id,
            release_title=RELEASE, origin="press", now=NOW,
        )  # fmt: skip
        state.set_grab_state(film.conn, grab, "completed", NOW)
        done = importer.import_job(
            DownloadJob(str(n), f"trk-{n}", "job", JobStatus.COMPLETED, "mm-movies", 0, 0, True),
            str(job),
        )
        assert done.result is Result.IMPORTED
    bodies = {p.read_bytes() for p in film.folder.iterdir()}
    assert bodies == {b"old film", b"the new film", b"copy 1", b"copy 2", b"copy 3"}
    hidden = [p for p in film.folder.iterdir() if p.name.startswith(run.ASIDE_PREFIX)]
    assert len(hidden) == 2

    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    film.tidy()

    assert [p.read_bytes() for p in film.folder.iterdir()] == [b"copy 3"]


# --- the old file on one disk, the new one on another ----------------------------


@pytest.fixture
def plex(monkeypatch) -> FakeMediaPlex:
    return FakeMediaPlex().install(monkeypatch)


def _on_another_disk(film, tmp_path):
    """The new copy moved to a folder of a second disk, as an import there records it."""
    archive = tmp_path / "Archive" / "films"
    other = store.add_root_folder(film.conn, "movie", str(archive), NOW)
    for name, root in (("Media", film.root_id), ("Archive", other)):
        disk = film.conn.execute(
            "INSERT INTO engine_disks (name, path, added_at) VALUES (?, ?, ?)",
            (name, str(tmp_path / name), NOW),
        ).lastrowid
        film.conn.execute("UPDATE engine_root_folders SET disk_id = ? WHERE id = ?", (disk, root))
    new = archive / film.folder.name / film.new.name
    new.parent.mkdir(parents=True)
    film.new.rename(new)
    film.new = new
    # The title's home moves with the new copy, so the old file says its own disk.
    for file_id, root in ((film.old_id, film.root_id), (film.new_id, other)):
        film.conn.execute(
            "UPDATE engine_movie_files SET root_folder_id = ? WHERE id = ?", (root, file_id)
        )
    film.conn.execute("UPDATE engine_movies SET root_folder_id = ?", (other,))
    film.conn.commit()


def _trash_stays(film):
    client = PlexClient(SERVER, TOKEN)
    return PlexScanner(lambda: film.conn, lambda _conn: client).trash_stays


def test_plex_keeps_its_trash_before_a_file_of_another_disk_goes(film, plex, tmp_path):
    _on_another_disk(film, tmp_path)
    assert plex.auto_empty
    scans = []

    film.tidy(trash_stays=_trash_stays(film), request_scan=scans.append)

    assert plex.auto_empty is False
    assert not film.old.exists() and film.row() is None
    assert film.new.read_bytes() == b"the new film"
    assert scans == [str(film.folder)]


def test_a_file_of_another_disk_stays_while_plex_is_silent(film, plex, tmp_path):
    _on_another_disk(film, tmp_path)
    plex.answers["GET", f"{SERVER}/:/prefs"] = requests.ConnectionError("down")

    film.tidy(trash_stays=_trash_stays(film))

    assert film.old.read_bytes() == b"old film" and film.row()["replaced_by"] == film.new_id


def test_a_file_on_a_disk_that_is_away_stays_on_record(film, tmp_path):
    _on_another_disk(film, tmp_path)
    away = tmp_path / "unplugged"
    film.root.rename(away)
    film.root.mkdir()
    # An empty mount point can hold a hidden file of the system's.
    (film.root / ".DS_Store").write_bytes(b"x")

    film.tidy(trash_stays=lambda: True)

    assert film.row()["replaced_by"] == film.new_id
    assert (away / film.folder.name / "old.mkv").exists()


def test_subtitles_follow_a_film_to_another_disk(film, tmp_path, monkeypatch):
    (film.folder / "old.en.srt").write_text("words")
    _on_another_disk(film, tmp_path)
    real = os.rename

    def rename(src, dst):
        if str(dst).startswith(str(tmp_path / "Archive")):
            raise OSError(errno.EXDEV, "across disks")
        real(src, dst)

    monkeypatch.setattr(os, "rename", rename)

    film.tidy(trash_stays=lambda: True)

    assert (film.new.parent / "new.en.srt").read_text() == "words"
    assert not film.old.exists() and not (film.folder / "old.en.srt").exists()


def test_a_file_its_title_was_parted_from_is_not_swept(film):
    film.conn.execute(
        "INSERT INTO engine_parted_files (kind, slot_id, file_id, parted_at, why)"
        " VALUES ('movie', ?, ?, ?, 'gone')",
        (film.id, film.old_id, NOW),
    )
    film.conn.commit()

    film.tidy()

    assert film.old.read_bytes() == b"old film"


@pytest.mark.parametrize("listed", ["a film", "an episode"])
def test_plexs_trash_waits_for_the_new_file_after_a_file_of_another_disk_goes(
    film, tmp_path, listed
):
    _on_another_disk(film, tmp_path)
    at = film.old if listed == "a film" else film.folder
    insert_media_item(
        film.conn, id="f1", plex_library_id=3, plex_rating_key="f1", file_path=str(at)
    )
    if listed == "an episode":
        episodes = json.dumps([{"key": "e1", "number": 1, "path": str(film.old)}])
        film.conn.execute(
            "UPDATE media_items SET media_type = 'tv_season', episode_keys = ?", (episodes,)
        )
        film.conn.commit()

    film.tidy(trash_stays=lambda: True)

    due = film.conn.execute("SELECT value FROM engine_meta WHERE key = 'disks:trash:3'").fetchone()
    key = "f1" if listed == "a film" else "e1"
    assert json.loads(due[0])["items"] == {key: str(film.new)}
