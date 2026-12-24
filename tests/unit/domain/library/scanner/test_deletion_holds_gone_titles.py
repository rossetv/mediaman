"""A due deletion leaves a file that a keep or a late watch of a title Plex lists no more holds."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from mediaman.domain.engine import current
from mediaman.domain.library.scanner.deletions import DeletionExecutor
from mediaman.domain.library.scanner.engine import ScanEngine
from mediaman.domain.library.scanner.repository._protection import follow_taken_keep
from mediaman.domain.library.scanner.repository.scheduled_actions import fetch_gone_library_ids
from mediaman.platform.db import init_db
from mediaman.shared.audit import log_audit
from mediaman.web.repository.kept import delete_protections
from tests.helpers.factories import (
    insert_admin_user,
    insert_kept_show,
    insert_media_item,
    insert_scheduled_action,
    scheduled_ids,
)
from tests.helpers.fake_engine import FakeEngine

_SEASON = {"media_type": "tv_season", "show_title": "Title"}


@pytest.fixture(autouse=True)
def _engine_on(monkeypatch):
    """A delete needs the running engine; this one holds no title, so only Plex's files go."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(
        current, "_published", [FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))]
    )


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


class _GoneLibrary:
    """Plex lists library 1 no more, and lists what it likes in 2 (films) and 4 (shows)."""

    @pytest.fixture(autouse=True)
    def _library(self, conn, tmp_path, monkeypatch, freezer):
        freezer.move_to(datetime(2026, 11, 24, 12, tzinfo=UTC))
        monkeypatch.setattr(
            "mediaman.domain.library.scanner.engine._drop_adult_picks", lambda *a, **k: None
        )
        monkeypatch.setattr(
            "mediaman.domain.library.scanner.engine._send_newsletter", lambda **k: None
        )
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
        self.conn, self.freezer = conn, freezer
        self.folder = tmp_path / "Title"
        self.folder.mkdir()
        self.ticked = ("2", "4")
        self.libraries = {"2": "movie", "4": "show"}
        self.listed = {"2": [], "4": []}
        self.plex = MagicMock()
        self.plex.get_movie_items.side_effect = lambda library: self.listed.get(library, [])
        self.plex.get_show_seasons.side_effect = self.listed.__getitem__
        self.plex.get_watch_history.return_value = []
        self.plex.get_season_watch_history.return_value = []

    def _file(self, name):
        file = self.folder / name
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(b"data")
        return file

    def _gone(self, path, files, library=1, key="10", **fields):
        """Store the title *key* as *library* had it, with the TMDB id 7."""
        insert_media_item(
            self.conn,
            id=key,
            plex_rating_key=key,
            plex_library_id=library,
            file_path=str(path),
            **fields,
        )
        self.conn.execute(
            "UPDATE media_items SET tmdb_id = 7, tracked_files = ? WHERE id = ?",
            (json.dumps([{"path": str(file), "size": 4} for file in files]), key),
        )
        self.conn.commit()

    def _keep(self, key="10", **fields):
        insert_scheduled_action(
            self.conn,
            media_item_id=key,
            token=f"keep-{key}",
            token_used=True,
            **({"action": "protected_forever", "execute_at": None} | fields),
        )
        self.conn.commit()

    def _keep_show(self, key="s1"):
        insert_kept_show(
            self.conn, show_rating_key=key, show_title="Title", action="protected_forever"
        )
        self.conn.commit()

    def _unkeep(self, key):
        """Remove the keep of the title or show *key* a minute on, as a person does."""
        self.freezer.tick(60)
        with self.conn:
            if delete_protections(self.conn, key):
                log_audit(self.conn, key, "unprotected", "Protection removed by admin (1 keep)")
            else:
                self.conn.execute("DELETE FROM kept_shows WHERE show_rating_key = ?", (key,))
                log_audit(self.conn, key, "removed_show_keep", "Show keep removed by admin")

    def _list(self, key, library, path, files, **fields):
        """Have Plex list *key* from now on: added long ago and never watched."""
        self.listed[str(library)].append(
            {
                "plex_rating_key": key,
                "title": key,
                "added_at": datetime(2020, 1, 1, tzinfo=UTC),
                "file_path": str(path),
                "file_size_bytes": 4,
                "tracked_files": [{"path": str(file), "size": 4} for file in files],
                **fields,
            }
        )

    def _scan(self, times, run="run_scan", every=timedelta(hours=2)):
        self.conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) "
            "VALUES ('plex_libraries', ?, '2026')",
            (json.dumps(self.ticked),),
        )
        self.conn.commit()
        for _ in range(times):
            engine = ScanEngine(
                conn=self.conn,
                plex_client=self.plex,
                library_ids=list(self.ticked),
                library_types=self.libraries,
                secret_key="test-key",
            )
            getattr(engine, run)()
            if run == "run_scan":
                self._delete(engine)
            self.freezer.tick(every)

    def _delete(self, engine):
        """Run the deletion pass over every due row, told what the scan found."""
        gone = fetch_gone_library_ids(self.conn, self.libraries)
        DeletionExecutor(conn=self.conn).execute(
            unread_libraries=engine._left_out,
            gone_libraries=gone,
            import_dates=engine._import_dates,
            only=scheduled_ids(self.conn),
        )

    def _scan_until_pruned(self):
        self._scan(2)
        assert not self.conn.execute("SELECT 1 FROM media_items WHERE id = '10'").fetchone()

    def _scan_until_due(self, *keys):
        """Scan twice, schedule *keys*, then pass once their grace period is over."""
        self._scan(2)
        self._schedule(*keys)
        assert self._scheduled() == set(keys)
        self._scan_past_grace()

    def _schedule(self, *keys, grace=timedelta(days=14)):
        """Line up *keys* for deletion once *grace* is over; one already lined up stays so."""
        for key in set(keys) - self._scheduled():
            assert self.conn.execute("SELECT 1 FROM media_items WHERE id = ?", (key,)).fetchone()
            insert_scheduled_action(
                self.conn,
                media_item_id=key,
                action="scheduled_deletion",
                token=f"del-{key}",
                token_used=False,
                scheduled_at=datetime.now(UTC).isoformat(),
                execute_at=(datetime.now(UTC) + grace).isoformat(),
            )
        self.conn.commit()

    def _scan_past_grace(self):
        self.freezer.tick(timedelta(days=15))
        self._scan(1)

    def _scheduled(self):
        rows = self.conn.execute(
            "SELECT media_item_id FROM scheduled_actions WHERE action = 'scheduled_deletion'"
        )
        return {row[0] for row in rows}

    def _said(self, key):
        rows = self.conn.execute(
            "SELECT detail FROM audit_log WHERE media_item_id = ? "
            "AND action = 'delete_awaiting_scan'",
            (key,),
        )
        return [row[0] for row in rows]


@pytest.mark.usefixtures("prune_gone_libraries")
class TestFileOfATitleOfAGoneLibraryListedLaterAsAnother(_GoneLibrary):
    """Once the title of library 1 is pruned, Plex lists a file of it as another title."""

    @pytest.mark.parametrize("ticked", [("2", "4"), ("1", "2", "4")], ids=["unticked", "ticked"])
    def test_a_file_of_a_kept_film_stays_though_a_film_with_other_files_has_it(self, ticked):
        self.ticked = ticked
        own, shared, other = self._file("a.mkv"), self._file("b.mkv"), self._file("d.mkv")
        self._gone(own, [own, shared])
        self._keep()
        self._scan_until_pruned()
        self._list("20", 2, other, [other, shared])

        self._scan_until_due("20")

        assert shared.exists()

    @pytest.mark.parametrize("kept", ["season", "show"])
    def test_the_files_of_a_kept_season_stay_though_listed_as_another_season(self, kept):
        episode = self._file("E1.mkv")
        self._gone(self.folder, [episode], season_number=1, show_rating_key="s1", **_SEASON)
        self._keep() if kept == "season" else self._keep_show()
        self._scan_until_pruned()
        self._list(
            "20", 4, self.folder, [episode], season_number=2, show_rating_key="s2", **_SEASON
        )

        self._scan_until_due("20")

        assert episode.exists()

    def test_the_file_of_a_kept_film_stays_though_listed_as_a_season(self):
        film = self._file("film.mkv")
        self._gone(film, [film])
        self._keep()
        self._scan_until_pruned()
        self._list("20", 4, self.folder, [film], season_number=1, show_rating_key="s2", **_SEASON)

        self._scan_until_due("20")

        assert film.exists()

    def test_a_file_of_a_film_watched_lately_stays_until_the_watch_is_too_long_ago(self):
        own, shared, other = self._file("a.mkv"), self._file("b.mkv"), self._file("d.mkv")
        self._gone(own, [own, shared], last_watched_at=datetime.now(UTC) - timedelta(days=1))
        self._scan_until_pruned()
        self._list("20", 2, other, [other, shared])

        self._scan_until_due("20")
        assert shared.exists()
        assert "watched lately" in self._said("20")[0]

        self.freezer.tick(timedelta(days=20))
        self._scan(1)
        assert shared.exists()
        assert "20" not in self._scheduled()
        self._schedule("20")
        self._scan_past_grace()
        assert not shared.exists()

    def test_the_deletion_held_stays_as_it_was_scheduled_and_says_once_that_a_keep_holds_it(self):
        own, shared, other = self._file("a.mkv"), self._file("b.mkv"), self._file("d.mkv")
        self._gone(own, [own, shared])
        self._keep()
        self._scan_until_pruned()
        self._list("20", 2, other, [other, shared])
        self._scan(1)
        self._schedule("20")
        scheduled = self.conn.execute(
            "SELECT id, action, execute_at FROM scheduled_actions WHERE media_item_id = '20'"
        ).fetchall()

        self._scan_until_due("20")
        self._scan(1)

        after = self.conn.execute(
            "SELECT id, action, execute_at FROM scheduled_actions WHERE media_item_id = '20'"
        ).fetchall()
        assert [tuple(row) for row in after] == [tuple(row) for row in scheduled]
        assert other.exists()
        said = self._said("20")
        assert len(said) == 1
        assert "kept" in said[0]

    def test_a_folder_that_holds_a_title_with_such_a_file_waits_too(self):
        film, part, episode = self._file("film.mkv"), self._file("part.mkv"), self._file("E1.mkv")
        self._gone(film, [film])
        self._keep()
        self._scan_until_pruned()
        self._list(
            "20", 4, self.folder, [episode], season_number=1, show_rating_key="s2", **_SEASON
        )
        self._list("21", 2, part, [part, film])

        self._scan_until_due("20", "21")

        assert (film.exists(), episode.exists()) == (True, True)

    def test_a_folder_goes_on_waiting_while_the_title_it_holds_is_held(self):
        film, part, episode = self._file("film.mkv"), self._file("part.mkv"), self._file("E1.mkv")
        self._gone(film, [film])
        self._keep()
        self._scan_until_pruned()
        self._list(
            "20", 4, self.folder, [episode], season_number=1, show_rating_key="s2", **_SEASON
        )
        self._list("21", 2, part, [part, film])
        self._scan_until_due("20", "21")
        rows = "SELECT id, execute_at FROM scheduled_actions WHERE action = 'scheduled_deletion'"
        scheduled = [tuple(row) for row in self.conn.execute(rows)]

        self._scan(2)

        assert [tuple(row) for row in self.conn.execute(rows)] == scheduled
        assert len(self._said("20")) == 1

    @pytest.mark.parametrize("watched", [False, True])
    def test_a_title_whose_hold_ended_does_not_go_with_the_folder_that_holds_it(self, watched):
        film, part, episode = self._file("film.mkv"), self._file("part.mkv"), self._file("E1.mkv")
        self._gone(film, [film])
        runs_out = datetime.now(UTC) + timedelta(days=30)
        self._keep(action="snoozed", execute_at=runs_out.isoformat())
        self._scan_until_pruned()
        self._list(
            "20", 4, self.folder, [episode], season_number=1, show_rating_key="s2", **_SEASON
        )
        self._scan(1)
        self._schedule("20")
        self._list("21", 2, part, [part, film])
        self._scan(1)
        self._schedule("21")
        # The folder was scheduled first, with a longer notice: it is due once the hold is over.
        self.conn.execute(
            "UPDATE scheduled_actions SET execute_at = ? WHERE media_item_id = '20'",
            ((runs_out + timedelta(days=1)).isoformat(),),
        )
        self.conn.commit()
        self._scan_past_grace()
        assert len(self._said("21")) == 1
        if watched:
            self.plex.get_watch_history.side_effect = lambda key: (
                [{"viewed_at": datetime.now(UTC)}] if key == "21" else []
            )

        self.freezer.tick(timedelta(days=20))
        self._scan(1)
        assert (film.exists(), part.exists(), episode.exists()) == (True, True, True)
        assert "21" not in self._scheduled()

        self._scan(1)
        assert (film.exists(), part.exists(), episode.exists()) == (True, True, True)

    def test_a_folder_that_waited_with_such_a_title_is_scheduled_afresh_with_it(self):
        film, part, episode = self._file("film.mkv"), self._file("part.mkv"), self._file("E1.mkv")
        self._gone(film, [film])
        runs_out = datetime.now(UTC) + timedelta(days=30)
        self._keep(action="snoozed", execute_at=runs_out.isoformat())
        self._scan_until_pruned()
        self._list(
            "20", 4, self.folder, [episode], season_number=1, show_rating_key="s2", **_SEASON
        )
        self._list("21", 2, part, [part, film])
        self._scan_until_due("20", "21")

        self.freezer.tick(timedelta(days=20))
        self._scan(1)

        assert (film.exists(), part.exists(), episode.exists()) == (True, True, True)
        assert self._scheduled() == set()

    def test_a_file_spelled_another_way_is_held_too(self):
        a, b, d = self._file("a.mkv"), self._file("b.mkv"), self._file("d.mkv")
        self._gone(a, [a, b])
        self._keep()
        self._scan_until_pruned()
        self._list("20", 2, d, [d, f"{self.folder}/./b.mkv"])

        self._scan_until_due("20")

        assert b.exists()

    def test_a_title_with_none_of_its_files_is_deleted_as_before(self):
        own, other = self._file("a.mkv"), self._file("d.mkv")
        self._gone(own, [own])
        self._keep()
        self._scan_until_pruned()
        self._list("20", 2, other, [other])

        self._scan_until_due("20")

        assert (own.exists(), other.exists()) == (True, False)

    def test_once_the_title_is_back_and_has_its_keep_another_with_its_file_is_not_held(self):
        own, shared, other = self._file("a.mkv"), self._file("b.mkv"), self._file("d.mkv")
        self._gone(own, [own, shared])
        self._keep()
        self._scan_until_pruned()
        self._list("30", 2, own, [own, shared])
        self._list("20", 2, other, [other, shared])

        self._scan_until_due("20")

        # The file the two have stays as one of a title in the library; nothing holds the other.
        assert (own.exists(), shared.exists(), other.exists()) == (True, True, False)

    def test_a_keep_that_ran_out_holds_no_file(self):
        own, shared, other = self._file("a.mkv"), self._file("b.mkv"), self._file("d.mkv")
        self._gone(own, [own, shared])
        self._keep(action="snoozed", execute_at=(datetime.now(UTC) + timedelta(days=7)).isoformat())
        self._scan_until_pruned()
        self._list("20", 2, other, [other, shared])

        self._scan_until_due("20")

        assert not shared.exists()

    def test_a_show_keep_a_person_removed_holds_no_file(self):
        episode = self._file("E1.mkv")
        self._gone(self.folder, [episode], season_number=1, show_rating_key="s1", **_SEASON)
        self._keep_show()
        self._scan_until_pruned()
        self._list(
            "20", 4, self.folder, [episode], season_number=2, show_rating_key="s2", **_SEASON
        )
        self._scan(2)
        self.conn.execute("DELETE FROM kept_shows WHERE show_rating_key = 's1'")
        self.conn.commit()

        self._scan_until_due("20")

        assert not episode.exists()


@pytest.mark.usefixtures("prune_gone_libraries")
class TestFilesOfAKeepATitleTook(_GoneLibrary):
    """Film "10" is kept with the files a and b; Plex lists a as the film "30", which takes the keep."""

    def _listed_as_two(self):
        """Prune the kept film, then have Plex list its files as the films "30" and "20"."""
        a, b = self._file("a.mkv"), self._file("b.mkv")
        self._gone(a, [a, b])
        self._keep()
        self._scan_until_pruned()
        self._list("30", 2, a, [a])
        self._list("20", 2, b, [b])
        return b

    def _when_due(self, key):
        return self.conn.execute(
            "SELECT execute_at FROM scheduled_actions WHERE media_item_id = ? "
            "AND action = 'scheduled_deletion'",
            (key,),
        ).fetchone()[0]

    @pytest.mark.parametrize("taken", ["before the prune", "after the prune"])
    @pytest.mark.parametrize("other", ["alone", "with another file"])
    def test_the_file_it_lacks_stays_though_listed_as_another_film(self, taken, other):
        a, b, d = self._file("a.mkv"), self._file("b.mkv"), self._file("d.mkv")
        self._gone(a, [a, b])
        self._keep()
        if taken == "before the prune":
            self._list("30", 2, a, [a])
        self._scan_until_pruned()
        if taken == "after the prune":
            self._list("30", 2, a, [a])
        if other == "alone":
            self._list("20", 2, b, [b])
        else:
            self._list("20", 2, d, [d, b])

        self._scan_until_due("20")

        assert b.exists()

    def test_it_stays_in_a_folder_of_its_own_and_whatever_ids_plex_gives_the_two(self):
        a, b = self._file("a.mkv"), self._file("Other/b.mkv")
        self._gone(a, [a, b])
        self._keep()
        self._scan_until_pruned()
        self._list("30", 2, a, [a], tmdb_id=8)
        self._list("20", 2, b, [b], tmdb_id=9)

        self._scan_until_due("20")

        assert b.exists()

    @pytest.mark.parametrize("taken", ["before the prune", "after the prune"])
    @pytest.mark.parametrize("kept", ["season", "show"])
    def test_the_episode_it_lacks_stays_though_listed_as_another_season(self, kept, taken):
        one, two = self._file("S1/E1.mkv"), self._file("S2/E2.mkv")
        self._gone(one.parent, [one, two], season_number=1, show_rating_key="s1", **_SEASON)
        self._keep() if kept == "season" else self._keep_show()
        took = {"season_number": 1, "show_rating_key": "s2", **_SEASON}
        if taken == "before the prune":
            self._list("30", 4, one.parent, [one], **took)
        self._scan_until_pruned()
        if taken == "after the prune":
            self._list("30", 4, one.parent, [one], **took)
        self._list("20", 4, two.parent, [two], season_number=2, show_rating_key="s3", **_SEASON)

        self._scan_until_due("20")

        assert two.exists()

    def test_the_file_a_film_that_took_it_by_its_other_file_lacks_stays(self):
        a, b, d = self._file("a.mkv"), self._file("b.mkv"), self._file("d.mkv")
        self._gone(a, [a, b])
        self._keep()
        self._scan_until_pruned()
        self._list("30", 2, b, [b])
        self._list("20", 2, d, [d, a])

        self._scan_until_due("20")

        assert a.exists()

    def test_the_episode_a_show_that_took_the_keep_by_its_ids_lacks_stays(self):
        one, two, new = self._file("S1/E1.mkv"), self._file("S2/E2.mkv"), self._file("S9/E9.mkv")
        self._gone(
            one.parent, [one, two], library=4, season_number=1, show_rating_key="s1", **_SEASON
        )
        self._keep_show()
        self._scan(1)
        assert not self.conn.execute("SELECT 1 FROM media_items WHERE id = '10'").fetchone()
        took = {"season_number": 1, "show_rating_key": "s2", "tmdb_id": 7, **_SEASON}
        self._list("30", 4, new.parent, [new], **took)
        self._list("20", 4, two.parent, [two], season_number=2, show_rating_key="s3", **_SEASON)

        self._scan_until_due("20")

        assert two.exists()

    @pytest.mark.parametrize("took", ["before the prune", "after the prune", "by its other file"])
    def test_the_file_goes_once_a_person_removes_the_keep_from_the_film_that_took_it(self, took):
        a, b, d = self._file("a.mkv"), self._file("b.mkv"), self._file("d.mkv")
        own, lacks = (b, a) if took == "by its other file" else (a, b)
        self._gone(a, [a, b])
        self._keep()
        if took == "before the prune":
            self._list("30", 2, own, [own])
        self._scan_until_pruned()
        if took != "before the prune":
            self._list("30", 2, own, [own])
        self._list("20", 2, d, [d, lacks])
        self._scan(2)
        self._schedule("20")
        self._unkeep("30")

        self._scan_past_grace()

        assert not lacks.exists()

    @pytest.mark.parametrize("took", ["before the prune", "after the prune", "by its ids"])
    def test_the_episode_goes_once_a_person_removes_the_keep_from_the_show_that_took_it(self, took):
        one, two, new = self._file("S1/E1.mkv"), self._file("S2/E2.mkv"), self._file("S9/E9.mkv")
        season = {"season_number": 1, **_SEASON}
        library = 4 if took == "by its ids" else 1
        self._gone(one.parent, [one, two], library=library, show_rating_key="s1", **season)
        self._keep_show()
        if took == "before the prune":
            self._list("30", 4, one.parent, [one], show_rating_key="s2", **season)
        self._scan_until_pruned()
        if took == "after the prune":
            self._list("30", 4, one.parent, [one], show_rating_key="s2", **season)
        elif took == "by its ids":
            self._list("30", 4, new.parent, [new], show_rating_key="s2", tmdb_id=7, **season)
        self._list("20", 4, two.parent, [two], season_number=2, show_rating_key="s3", **_SEASON)
        self._scan(2)
        self._schedule("20")
        self._unkeep("s2")

        self._scan_past_grace()

        assert not two.exists()

    def test_the_show_keep_stands_for_a_season_no_show_took_though_the_taker_of_another_lost_it(
        self,
    ):
        one, two = self._file("S1/E1.mkv"), self._file("S2/E2.mkv")
        self._gone(one.parent, [one], season_number=1, show_rating_key="s1", **_SEASON)
        self._gone(two.parent, [two], key="11", season_number=2, show_rating_key="s1", **_SEASON)
        self._keep_show()
        self._scan_until_pruned()
        self._list("30", 4, one.parent, [one], season_number=1, show_rating_key="s2", **_SEASON)
        self._list("20", 4, two.parent, [two], season_number=3, show_rating_key="s3", **_SEASON)
        self._scan(2)
        self._schedule("20")
        self._unkeep("s2")

        self._scan_past_grace()

        assert two.exists()

    @pytest.mark.parametrize("ended", ["removed by a person", "ran out"])
    def test_a_keep_that_ended_before_the_other_film_was_due_holds_nothing(self, ended):
        a, b = self._file("a.mkv"), self._file("b.mkv")
        self._gone(a, [a, b])
        if ended == "ran out":
            runs_out = datetime.now(UTC) + timedelta(days=7)
            self._keep(action="snoozed", execute_at=runs_out.isoformat())
        else:
            self._keep()
        self._scan_until_pruned()
        self._list("30", 2, a, [a])
        self._list("20", 2, b, [b])
        self._scan(2)
        self._schedule("20")
        if ended == "removed by a person":
            with self.conn:
                delete_protections(self.conn, "30")

        self._scan_past_grace()

        assert not b.exists()

    @pytest.mark.parametrize("removed", [False, True])
    def test_what_is_held_follows_the_new_key_plex_gives_the_title_that_took_the_keep(
        self, removed
    ):
        b = self._listed_as_two()
        self._scan(2)
        self._schedule("20")
        self.listed["2"][0]["plex_rating_key"] = "31"
        self._scan(1)
        assert not self.conn.execute("SELECT 1 FROM media_items WHERE id = '30'").fetchone()
        if removed:
            with self.conn:
                delete_protections(self.conn, "31")

        self._scan_past_grace()

        assert b.exists() is not removed

    def test_once_its_keep_ends_the_held_deletion_is_cancelled_and_the_film_goes_when_lined_up_again(
        self,
    ):
        b = self._listed_as_two()
        self._scan_until_due("20")
        assert b.exists()

        with self.conn:
            delete_protections(self.conn, "30")
        self._scan(1)
        assert b.exists()
        assert "20" not in self._scheduled()

        self._schedule("20")
        assert b.exists()
        self._scan_past_grace()
        assert not b.exists()

    def test_one_watched_while_it_was_held_is_not_scheduled_again(self):
        b = self._listed_as_two()
        self._scan_until_due("20")
        self.plex.get_watch_history.side_effect = lambda key: (
            [{"viewed_at": datetime.now(UTC)}] if key == "20" else []
        )
        with self.conn:
            delete_protections(self.conn, "30")

        self._scan(2)
        self._scan_past_grace()

        assert "20" not in self._scheduled()
        assert b.exists()

    def test_the_hold_that_ended_is_told_in_the_history(self):
        self._listed_as_two()
        self._scan_until_due("20")
        with self.conn:
            delete_protections(self.conn, "30")

        self._scan(1)

        said = self.conn.execute(
            "SELECT detail FROM audit_log WHERE media_item_id = '20' AND action = 'delete_refused'"
        ).fetchall()
        assert len(said) == 1
        assert "cancelled" in said[0][0]


@pytest.mark.usefixtures("prune_gone_libraries")
class TestKeepAnotherTitleWithTheFileRefused(_GoneLibrary):
    """ "10" and "30" have the file a and were both kept; a person removed the keep of "30"."""

    @pytest.mark.parametrize("files", ["one file", "two files"])
    @pytest.mark.parametrize("kind", ["film", "season", "show"])
    def test_the_file_stays_while_the_keep_of_the_title_that_is_gone_stands(self, kind, files):
        a, b = self._file("S1/a.mkv"), self._file("S1/b.mkv")
        own = [a, b] if files == "two files" else [a]
        if kind == "film":
            self._gone(a, own)
            self._gone(a, [a], library=2, key="30")
            self._list("30", 2, a, [a])
        else:
            season = {"season_number": 1, **_SEASON}
            self._gone(a.parent, own, show_rating_key="s1", **season)
            self._gone(a.parent, [a], library=4, key="30", show_rating_key="s2", **season)
            self._list("30", 4, a.parent, [a], show_rating_key="s2", **season)
        if kind == "show":
            self._keep_show("s1")
            self._keep_show("s2")
            self._unkeep("s2")
        else:
            self._keep("10")
            self._keep("30")
            self._unkeep("30")
        self._scan_until_pruned()

        self._scan_until_due("30")

        assert a.exists()

    def test_it_stays_though_the_show_that_refused_the_keep_is_listed_where_the_season_was(self):
        a = self._file("S1/a.mkv")
        season = {"season_number": 1, **_SEASON}
        self._gone(a.parent, [a], show_rating_key="s1", **season)
        self._keep_show("s1")
        self._keep_show("s2")
        self._unkeep("s2")
        self._scan_until_pruned()
        self._list("30", 4, a.parent, [a], show_rating_key="s2", **season)

        self._scan_until_due("30")

        assert a.exists()

    def test_it_stays_too_while_the_library_that_is_gone_is_still_ticked(self):
        self.ticked = ("1", "2", "4")
        a = self._file("a.mkv")
        self._gone(a, [a])
        self._gone(a, [a], library=2, key="30")
        self._list("30", 2, a, [a])
        self._keep("10")
        self._keep("30")
        self._unkeep("30")
        self._scan_until_pruned()

        self._scan_until_due("30")

        assert a.exists()


class TestGoneLibraryAsShipped(_GoneLibrary):
    """The titles of library 1 stay stored, however long Plex does not list it."""

    _WEEK = timedelta(days=7)

    def _rows(self, query):
        return [tuple(row) for row in self.conn.execute(query)]

    def _stored(self):
        """Return what is stored of the titles of library 1, their keeps and their watches."""
        return [
            self._rows(query)
            for query in (
                "SELECT id, unlisted, last_watched_at FROM media_items WHERE plex_library_id = 1",
                "SELECT media_item_id, action, execute_at FROM scheduled_actions",
                "SELECT show_rating_key, action FROM kept_shows",
                "SELECT rating_key, media_item_id, position_s, credited_at FROM watch_progress",
                "SELECT media_item_id FROM pruned_keeps",
                "SELECT media_item_id FROM pruned_watches",
                "SELECT rating_key FROM pruned_progress",
            )
        ]

    def _marked(self):
        stored = self.conn.execute("SELECT value FROM settings WHERE key = 'gone_libraries'")
        return json.loads(stored.fetchone()[0])

    @pytest.mark.parametrize("ticked", [("2", "4"), ("1", "2", "4")], ids=["unticked", "ticked"])
    @pytest.mark.parametrize("run", ["run_scan", "sync_library"])
    def test_its_titles_stay_with_their_keeps_and_watches_and_nothing_is_scheduled(
        self, run, ticked
    ):
        self.ticked = ticked
        kept, watched, episode = self._file("a.mkv"), self._file("b.mkv"), self._file("S1/E1.mkv")
        now = datetime.now(UTC)
        self._gone(kept, [kept])
        self._keep()
        self._gone(watched, [watched], key="11", last_watched_at=now)
        self._gone(
            episode.parent, [episode], key="12", season_number=1, show_rating_key="s1", **_SEASON
        )
        self._keep_show()
        insert_admin_user(self.conn, username="anna")
        self.conn.execute(
            "INSERT INTO watch_progress (username, rating_key, media_item_id, position_s, "
            "credited_at, updated_at) VALUES ('anna', '11', '11', 60, ?, '2026')",
            (now.isoformat(),),
        )
        # Library 2 has a copy of the kept film, which its keep covers.
        copy = self._file("c.mkv")
        self._list("20", 2, copy, [copy], tmdb_id=7)
        stored = self._stored()

        self._scan(8, run, every=self._WEEK)

        assert self._stored() == stored
        assert self._scheduled() == set()
        assert all(file.exists() for file in (kept, watched, episode, copy))

    @pytest.mark.parametrize("held_by", ["keep", "watch"])
    def test_a_file_of_its_title_stays_though_what_held_it_is_long_over(self, held_by):
        own, shared, other = self._file("a.mkv"), self._file("b.mkv"), self._file("d.mkv")
        now = datetime.now(UTC)
        self._gone(own, [own, shared], last_watched_at=now if held_by == "watch" else None)
        if held_by == "keep":
            self._keep(action="snoozed", execute_at=(now + timedelta(days=30)).isoformat())
        self._list("20", 2, other, [other, shared])

        self._scan(1, every=self._WEEK)
        self._schedule("20")
        self._scan(11, every=self._WEEK)

        assert (own.exists(), shared.exists(), other.exists()) == (True, True, True)
        said = self._said("20")
        assert said
        assert all("while" in why and "does not list its library" in why for why in said)

    @pytest.mark.parametrize("run", ["run_scan", "sync_library"])
    def test_it_is_still_noted_since_when_it_is_gone_until_plex_lists_it_again(self, run):
        film = self._file("a.mkv")
        self._gone(film, [film])
        since = datetime.now(UTC).isoformat()

        self._scan(3, run, every=self._WEEK)
        assert self._marked() == {"1": since}

        self.libraries["1"] = "movie"
        self._scan(1, run)
        assert self._marked() == {}

        del self.libraries["1"]
        again = datetime.now(UTC).isoformat()
        self._scan(3, run, every=self._WEEK)
        assert self._marked() == {"1": again}

    def test_a_due_title_that_may_be_one_of_its_goes_on_waiting(self):
        film, copy = self._file("a.mkv"), self._file("b.mkv")
        self._gone(film, [film])
        self._list("20", 2, copy, [copy], tmdb_id=7)

        self._scan(1, every=self._WEEK)
        self._schedule("20")
        self._scan(7, every=self._WEEK)

        assert copy.exists()
        assert len(self._said("20")) == 1


class TestTitlePrunedFromAListedLibraryAsShipped(_GoneLibrary):
    """Plex lists every library; a title of 2 is listed no more, but a file of it is as another."""

    def _relisted(self, held_by, as_season=False):
        film, other = self._file("a.mkv"), self._file("d.mkv")
        watched = datetime.now(UTC) - timedelta(days=1) if held_by == "watch" else None
        self._gone(film, [film], library=2, last_watched_at=watched)
        if held_by == "keep":
            self._keep()
        if as_season:
            season = {"season_number": 2, "show_rating_key": "s2", **_SEASON}
            self._list("20", 4, self.folder, [film], **season)
        else:
            self._list("20", 2, other, [other, film])
        self.freezer.tick(60)
        self._scan_until_pruned()
        return film

    @pytest.mark.parametrize(
        ("held_by", "as_season"), [("keep", False), ("keep", True), ("watch", True)]
    )
    def test_its_file_stays_past_the_notice_of_the_other(self, held_by, as_season):
        film = self._relisted(held_by, as_season)

        self._scan_until_due("20")

        assert film.exists()
        assert len(self._said("20")) == 1

    @pytest.mark.parametrize("show_kept", [False, True])
    def test_a_season_listed_as_another_number_stays(self, show_kept):
        episode = self._file("E1.mkv")
        season = {"show_rating_key": "s1", **_SEASON}
        self._gone(self.folder, [episode], library=4, season_number=1, **season)
        self._keep_show() if show_kept else self._keep()
        self._list(
            "20", 4, self.folder, [episode], season_number=2, **season | {"show_rating_key": "s2"}
        )
        self.freezer.tick(60)
        self._scan_until_pruned()

        self._scan(2)
        self._schedule("20")
        self._scan_past_grace()

        assert episode.exists()

    def test_once_its_keep_is_removed_the_other_gets_a_new_notice(self):
        film = self._relisted("keep")
        self._scan_until_due("20")
        with self.conn:
            self.conn.execute("DELETE FROM pruned_keeps WHERE action = 'protected_forever'")

        self._scan(1)
        assert film.exists()
        self._schedule("20")
        self._scan_past_grace()
        assert not film.exists()

    @pytest.mark.parametrize("stored", [None, "{bad", "[1]"])
    def test_a_keep_whose_files_cannot_be_read_holds_its_folder(self, stored):
        film = self._relisted("keep")
        self._scan(1)
        self._schedule("20")
        with self.conn:
            self.conn.execute(
                "UPDATE pruned_keeps SET tracked_files = ? WHERE action = 'held'", (stored,)
            )

        self._scan_past_grace()

        assert film.exists()

    @pytest.mark.parametrize("stored", ["{bad", "[]"])
    def test_a_keep_whose_owner_cannot_be_read_still_holds(self, stored):
        film = self._relisted("keep")
        self._scan(1)
        self._schedule("20")
        with self.conn:
            self.conn.execute(
                "UPDATE pruned_keeps SET given_to = ? WHERE action = 'held'", (stored,)
            )

        self._scan_past_grace()

        assert film.exists()

    def test_a_late_watch_whose_files_cannot_be_read_holds_its_folder(self):
        film = self._relisted("watch", as_season=True)
        self._scan(1)
        self._schedule("20")
        with self.conn:
            self.conn.execute("UPDATE pruned_watches SET tracked_files = '{bad'")

        self._scan_past_grace()

        assert film.exists()

    @pytest.mark.parametrize("owner", [None, "[]", "{bad", "5"])
    def test_a_hold_whose_owner_cannot_be_read_ends_with_the_last_keep_and_stops_no_scan(
        self, owner
    ):
        film = self._relisted("keep")
        self._scan_until_due("20")
        self._gone(self._file("z.mkv"), [], library=2, key="30")
        self._list("30", 2, self.folder / "z.mkv", [])
        self._keep("30")
        with self.conn:
            self.conn.execute(
                "UPDATE pruned_keeps SET given_to = ? WHERE action = 'held'", (owner,)
            )
            self.conn.execute("DELETE FROM pruned_keeps WHERE action != 'held'")
        follow_taken_keep(self.conn, "10", ["30"])
        self._scan(1)
        assert film.exists()
        assert "20" in self._scheduled()

        self._unkeep("30")
        self._scan(1)
        assert "20" not in self._scheduled()

    @pytest.mark.parametrize("path", ["", "/film.mkv"])
    def test_a_keep_with_no_folder_and_unreadable_files_holds_no_other_title(self, path):
        self._relisted("keep")
        other = self._file("other.mkv")
        self._list("40", 2, other, [other])
        with self.conn:
            self.conn.execute(
                "UPDATE pruned_keeps SET tracked_files = NULL, file_path = ? WHERE action = 'held'",
                (path,),
            )

        self._scan(2)
        self._schedule("40")
        self._scan_past_grace()

        assert not other.exists()
