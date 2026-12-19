"""Tests that the deletion pass deletes a title Radarr or Sonarr holds through it."""

from __future__ import annotations

import json
import shutil
from unittest.mock import MagicMock

import pytest
import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError

from mediaman.domain.acquisition.base import ArrError
from mediaman.domain.library.scanner import deletions
from mediaman.domain.library.scanner.deletions import DeletionExecutor
from mediaman.platform.db import init_db
from mediaman.platform.http import SafeHTTPError
from tests.helpers.factories import insert_media_item, insert_scheduled_action


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


@pytest.fixture
def root(tmp_path, monkeypatch):
    root = tmp_path / "library"
    (root / "Other").mkdir(parents=True)
    (root / "Other" / "other.mkv").write_bytes(b"x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    monkeypatch.setattr(deletions, "_ARR_GONE_WAIT_SECONDS", 0)
    return root


def _due(conn, media_id, files, *, file_path, **fields):
    ids = {k: fields.pop(k) for k in ("tmdb_id", "tvdb_id") if k in fields}
    insert_media_item(
        conn,
        id=media_id,
        title=media_id,
        plex_rating_key=media_id,
        file_path=str(file_path),
        **fields,
    )
    tracked = [{"path": str(f), "size": f.stat().st_size} for f in files]
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = ?", (json.dumps(tracked), media_id)
    )
    for column, value in ids.items():
        conn.execute(f"UPDATE media_items SET {column} = ? WHERE id = ?", (value, media_id))
    insert_scheduled_action(
        conn,
        media_item_id=media_id,
        action="scheduled_deletion",
        token=f"tok-{media_id}",
        execute_at="2020-01-01",
        token_used=False,
        delete_status="pending",
    )
    conn.commit()


@pytest.fixture
def film(conn, root):
    """A due film Radarr holds: <root>/Film (2020)/Film (2020).mkv, TMDB id 603, Radarr id 42."""
    video = root / "Film (2020)" / "Film (2020).mkv"
    video.parent.mkdir()
    video.write_bytes(b"film")
    (video.parent / "Film (2020).en.srt").write_bytes(b"subs")
    _due(conn, "m1", [video], file_path=video, radarr_id=42, tmdb_id=603)
    return video


def _radarr(film, *, removes=True, **entry):
    """A Radarr whose entry is *film*'s; its delete removes the folder unless *removes* is False."""
    held = {
        "id": 42,
        "tmdbId": 603,
        "path": "/movies/Film (2020)",
        "hasFile": True,
        "movieFile": {"relativePath": film.name, "size": film.stat().st_size},
        **entry,
    }
    radarr = MagicMock()
    radarr.get_movie_by_id.return_value = held
    radarr.get_movie_by_tmdb.return_value = held

    def delete_movie(_movie_id):
        if removes:
            shutil.rmtree(film.parent)

    radarr.delete_movie.side_effect = delete_movie
    return radarr


@pytest.fixture
def season(conn, root):
    """A due season 1 Sonarr holds: <root>/Show/Season 1, two episodes, TVDB id 81189."""
    folder = root / "Show" / "Season 1"
    folder.mkdir(parents=True)
    episodes = [folder / "Show - S01E01.mkv", folder / "Show - S01E02.mkv"]
    for number, episode in enumerate(episodes, 1):
        episode.write_bytes(b"x" * number)
    _due(
        conn,
        "s1",
        episodes,
        file_path=folder,
        media_type="tv_season",
        season_number=1,
        sonarr_id=7,
        tvdb_id=81189,
    )
    return episodes


def _sonarr(episodes):
    """A Sonarr listing *episodes* as season 1's files; its delete removes the files it is given."""
    listed = {
        number: {
            "id": number,
            "seasonNumber": 1,
            "relativePath": f"Season 1/{episode.name}",
            "size": episode.stat().st_size,
        }
        for number, episode in enumerate(episodes, 1)
    }
    sonarr = MagicMock()
    sonarr.get_series_by_id.return_value = {
        "id": 7,
        "tvdbId": 81189,
        "path": "/tv/Show",
        "seasons": [{"seasonNumber": 1}],
    }
    sonarr.get_episode_files.side_effect = lambda _series_id: list(listed.values())

    def delete_files(ids):
        for file_id in ids:
            episodes[file_id - 1].unlink()
            listed.pop(file_id)

    sonarr.delete_episode_files.side_effect = delete_files
    return sonarr


def _actions(conn, media_id):
    return [
        row["action"]
        for row in conn.execute(
            "SELECT action FROM audit_log WHERE media_item_id = ? ORDER BY id", (media_id,)
        )
    ]


def _details(conn, media_id, action):
    return [
        row["detail"]
        for row in conn.execute(
            "SELECT detail FROM audit_log WHERE media_item_id = ? AND action = ?",
            (media_id, action),
        )
    ]


def _pending(conn, media_id):
    row = conn.execute(
        "SELECT delete_status FROM scheduled_actions WHERE media_item_id = ?", (media_id,)
    ).fetchone()
    return row is not None and row["delete_status"] == "pending"


class TestRadarr:
    def test_a_film_radarr_holds_is_deleted_through_radarr(self, conn, film):
        radarr = _radarr(film)

        result = DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        radarr.delete_movie.assert_called_once_with(42)
        assert result == {"deleted": 1, "reclaimed_bytes": 4}
        assert "deleted" in _actions(conn, "m1")

    def test_a_film_plex_has_no_tmdb_id_for_is_found_by_its_radarr_id(self, conn, film):
        conn.execute("UPDATE media_items SET tmdb_id = NULL WHERE id = 'm1'")
        conn.commit()
        radarr = _radarr(film)

        result = DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        radarr.get_movie_by_id.assert_called_with(42)
        radarr.delete_movie.assert_called_once_with(42)
        assert result["deleted"] == 1

    def test_a_file_radarr_leaves_on_disk_is_not_removed_by_mediaman_nor_booked(self, conn, film):
        radarr = _radarr(film, removes=False)

        result = DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert film.exists() and (film.parent / "Film (2020).en.srt").exists()
        assert result["deleted"] == 0
        assert _pending(conn, "m1")
        (detail,) = _details(conn, "m1", "delete_incomplete")
        assert "Radarr" in detail and "still on disk" in detail

    @pytest.mark.parametrize(
        "failure",
        [requests.ConnectionError("refused"), requests.ReadTimeout("slow")],
        ids=["down", "slow"],
    )
    def test_a_radarr_giving_no_answer_leaves_the_film_until_it_does(self, conn, film, failure):
        radarr = _radarr(film)
        radarr.get_movie_by_id.side_effect = failure

        result = DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert film.exists()
        assert result["deleted"] == 0
        assert _pending(conn, "m1")
        radarr.delete_movie.assert_not_called()
        (detail,) = _details(conn, "m1", "delete_awaiting_scan")
        assert "Radarr gave no answer" in detail

    def test_a_lookup_failing_unexpectedly_leaves_the_film_and_the_pass_goes_on(
        self, conn, root, film
    ):
        other = root / "Other" / "other.mkv"
        _due(conn, "m2", [other], file_path=other)
        radarr = _radarr(film)
        radarr.get_movie_by_id.side_effect = KeyError("id")

        result = DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert film.exists() and not other.exists()
        assert result["deleted"] == 1
        assert "Radarr returned an error" in _details(conn, "m1", "delete_awaiting_scan")[0]

    def test_a_radarr_set_up_but_unusable_leaves_the_film(self, conn, film):
        result = DeletionExecutor(conn=conn, unusable_arrs={"Radarr"}).execute()

        assert film.exists()
        assert result["deleted"] == 0
        assert _pending(conn, "m1")
        assert "Radarr cannot be used now" in _details(conn, "m1", "delete_awaiting_scan")[0]

    def test_a_radarr_that_fails_the_delete_leaves_what_is_on_disk_unbooked(self, conn, film):
        radarr = _radarr(film)
        radarr.delete_movie.side_effect = requests.ConnectionError("reset")

        result = DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert film.exists()
        assert result["deleted"] == 0
        assert "did not finish the delete" in _details(conn, "m1", "delete_incomplete")[0]

    def test_a_film_radarr_has_no_entry_for_is_removed_by_mediaman_as_before(self, conn, film):
        radarr = _radarr(film)
        radarr.get_movie_by_id.return_value = radarr.get_movie_by_tmdb.return_value = None

        result = DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert not film.exists()
        assert result["deleted"] == 1
        radarr.delete_movie.assert_not_called()

    @pytest.mark.parametrize(
        "movie_file",
        [{"relativePath": "Film (2020).mkv", "size": 9_000}, None],
        ids=["other-size", "not-described"],
    )
    def test_a_film_radarr_holds_otherwise_than_mediaman_tracks_is_left(
        self, conn, film, movie_file
    ):
        radarr = _radarr(film, movieFile=movie_file)

        result = DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert film.exists()
        assert result["deleted"] == 0
        assert _pending(conn, "m1")
        radarr.delete_movie.assert_not_called()
        assert len(_details(conn, "m1", "delete_refused")) == 1

    def test_a_folder_radarr_would_take_with_another_items_file_is_left(self, conn, root, film):
        extra = film.parent / "Extras" / "Behind the scenes.mkv"
        extra.parent.mkdir()
        extra.write_bytes(b"extra")
        insert_media_item(conn, id="x1", title="Extras", plex_rating_key="x1", file_path=str(extra))
        conn.commit()
        radarr = _radarr(film)

        DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert extra.exists() and film.exists()
        radarr.delete_movie.assert_not_called()
        (detail,) = _details(conn, "m1", "delete_refused")
        assert "Extras" in detail

    def test_a_film_outside_the_delete_folders_is_not_given_to_radarr(
        self, conn, film, tmp_path, monkeypatch
    ):
        elsewhere = tmp_path / "elsewhere"
        (elsewhere / "a").mkdir(parents=True)
        (elsewhere / "a" / "b.mkv").write_bytes(b"x")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(elsewhere))
        radarr = _radarr(film)

        DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert film.exists()
        radarr.delete_movie.assert_not_called()

    def test_a_keep_landing_while_radarr_is_asked_stops_the_delete(self, conn, db_path, film):
        radarr = _radarr(film)
        other = init_db(str(db_path))
        looked = radarr.get_movie_by_id.return_value

        def kept_meanwhile(_movie_id):
            other.execute("UPDATE scheduled_actions SET action = 'protected_forever'")
            other.commit()
            return looked

        radarr.get_movie_by_id.side_effect = kept_meanwhile

        result = DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert film.exists()
        assert result["deleted"] == 0
        radarr.delete_movie.assert_not_called()


class TestSonarr:
    def test_a_season_sonarr_holds_has_its_files_deleted_through_sonarr(self, conn, season):
        sonarr = _sonarr(season)

        result = DeletionExecutor(conn=conn, sonarr_client=sonarr).execute()

        sonarr.delete_episode_files.assert_called_once_with((1, 2))
        assert result == {"deleted": 1, "reclaimed_bytes": 3}
        sonarr.unmonitor_season.assert_called_once_with(7, 1)

    def test_a_season_sonarr_lists_no_file_of_is_removed_by_mediaman_as_before(self, conn, season):
        sonarr = _sonarr(season)
        sonarr.get_episode_files.side_effect = lambda _series_id: []

        result = DeletionExecutor(conn=conn, sonarr_client=sonarr).execute()

        assert not any(episode.exists() for episode in season)
        assert result["deleted"] == 1
        sonarr.delete_episode_files.assert_not_called()

    def test_a_season_with_an_episode_sonarr_does_not_hold_is_left(self, conn, season):
        sonarr = _sonarr(season[:1])

        result = DeletionExecutor(conn=conn, sonarr_client=sonarr).execute()

        assert all(episode.exists() for episode in season)
        assert result["deleted"] == 0
        sonarr.delete_episode_files.assert_not_called()
        assert len(_details(conn, "s1", "delete_refused")) == 1


def _deleted_bytes(conn, media_id):
    return [
        row["space_reclaimed_bytes"]
        for row in conn.execute(
            "SELECT space_reclaimed_bytes FROM audit_log "
            "WHERE media_item_id = ? AND action = 'deleted'",
            (media_id,),
        )
    ]


def _radarr_finishing_late(film):
    """A Radarr whose delete drops the entry at once but leaves the folder on disk for now."""
    radarr = _radarr(film, removes=False)

    def delete_movie(_movie_id):
        radarr.get_movie_by_id.return_value = radarr.get_movie_by_tmdb.return_value = None

    radarr.delete_movie.side_effect = delete_movie
    return radarr


def _transport_error(cause: Exception) -> SafeHTTPError:
    """The error the HTTP client raises for a request that failed with *cause*."""
    error = SafeHTTPError(0, f"transport error: {type(cause).__name__}", "radarr/api/v3/movie/42")
    error.__cause__ = cause
    return error


def _refused_connection() -> requests.ConnectionError:
    reason = NewConnectionError(None, "Failed to establish a new connection: refused")
    return requests.ConnectionError(MaxRetryError(None, "/api/v3/movie/42", reason))


def _arr_marks(conn, media_id):
    row = conn.execute(
        "SELECT removed_files FROM scheduled_actions WHERE media_item_id = ?", (media_id,)
    ).fetchone()
    return json.loads(row["removed_files"] or "{}").get("arr", {})


class TestDeleteFinishingLater:
    @pytest.mark.parametrize(
        "failure",
        [
            ArrError("Radarr said 500"),
            _transport_error(_refused_connection()),
            _transport_error(requests.ConnectTimeout("connect timed out")),
        ],
        ids=["refused", "connection-refused", "connect-timeout"],
    )
    def test_a_delete_refused_or_never_sent_leaves_no_mark_to_book_a_later_removal(
        self, conn, tmp_path, film, failure
    ):
        radarr = _radarr(film)
        radarr.delete_movie.side_effect = failure
        DeletionExecutor(conn=conn, radarr_client=radarr).execute()
        assert _pending(conn, "m1")
        assert _arr_marks(conn, "m1") == {}

        # Someone moves the folder away by hand; nothing deleted it.
        shutil.move(film.parent, tmp_path / "moved")
        deletions.recover_stuck_deletions(conn)
        radarr.delete_movie.side_effect = None
        DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert not _deleted_bytes(conn, "m1")

    def test_a_delete_that_timed_out_after_it_was_sent_keeps_its_mark(self, conn, film):
        radarr = _radarr(film, removes=False)
        radarr.delete_movie.side_effect = _transport_error(requests.ReadTimeout("slow"))

        DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert list(_arr_marks(conn, "m1")) == [str(film)]

    def test_a_refused_delete_leaves_the_mark_of_an_earlier_one_that_may_still_act(
        self, conn, film
    ):
        radarr = _radarr(film, removes=False)
        radarr.delete_movie.side_effect = _transport_error(requests.ReadTimeout("slow"))
        DeletionExecutor(conn=conn, radarr_client=radarr).execute()
        earlier = _arr_marks(conn, "m1")

        radarr.delete_movie.side_effect = ArrError("Radarr said 500")
        DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert _arr_marks(conn, "m1") == earlier

    def test_a_radarr_delete_finishing_after_the_wait_is_booked_once_its_files_go(self, conn, film):
        radarr = _radarr_finishing_late(film)
        DeletionExecutor(conn=conn, radarr_client=radarr).execute()
        assert _pending(conn, "m1") and not _deleted_bytes(conn, "m1")

        shutil.rmtree(film.parent)
        DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert _deleted_bytes(conn, "m1") == [4]
        radarr.delete_movie.assert_called_once_with(42)

    def test_a_crash_after_radarr_deleted_is_booked_by_recovery(self, conn, film, monkeypatch):
        def crash(*_args):
            raise RuntimeError("process died")

        monkeypatch.setattr(DeletionExecutor, "_commit_record", crash)
        with pytest.raises(RuntimeError):
            DeletionExecutor(conn=conn, radarr_client=_radarr(film)).execute()

        assert deletions.recover_stuck_deletions(conn) != []
        assert _deleted_bytes(conn, "m1") == [4]

    def test_files_gone_with_their_delete_folder_emptied_are_not_booked(self, conn, root, film):
        radarr = _radarr_finishing_late(film)
        DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        # The media mount dropped: its mount point is left empty.
        shutil.rmtree(root)
        root.mkdir()
        DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert not _deleted_bytes(conn, "m1")
        (record,) = conn.execute("SELECT removed_files FROM scheduled_actions").fetchall()
        assert json.loads(record["removed_files"])["paths"] == []

    def test_a_sonarr_delete_finishing_later_is_booked_and_its_bare_folders_go(
        self, conn, root, season
    ):
        sonarr = _sonarr(season)
        sonarr.delete_episode_files.side_effect = lambda _ids: None
        DeletionExecutor(conn=conn, sonarr_client=sonarr).execute()
        assert not _deleted_bytes(conn, "s1")

        sonarr.get_episode_files.side_effect = lambda _series_id: []
        for episode in season:
            episode.unlink()
        DeletionExecutor(conn=conn, sonarr_client=sonarr).execute()

        assert _deleted_bytes(conn, "s1") == [3]
        assert not (root / "Show").exists()


def test_the_season_folder_sonarr_left_bare_is_removed_but_not_the_delete_folder(
    conn, root, season
):
    DeletionExecutor(conn=conn, sonarr_client=_sonarr(season)).execute()

    assert not (root / "Show").exists()
    assert root.exists()
