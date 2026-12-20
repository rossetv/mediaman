"""Tests for the shared delete service: a preview that deletes nothing, and a confirm that keeps
every safety check the web delete has."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.media_actions import deletion
from mediaman.domain.media_actions.deletion import (
    DeletePlan,
    DeleteRefused,
    delete_confirm,
    delete_preview,
)
from mediaman.web.repository.library_api import MediaDeleteSnapshot
from tests.helpers.factories import insert_media_item, insert_scheduled_action

SECRET = "test-secret"


@pytest.fixture(autouse=True)
def _fresh_limits_and_nothing_plays():
    for limiter in (
        deletion._DELETE_LIMITER,
        deletion._DELETES_WITHOUT_PASSWORD,
        deletion._USER_DELETES_WITHOUT_PASSWORD,
    ):
        limiter.reset()
    with patch.object(
        deletion, "playing_now", return_value=PlayingNow(frozenset(), frozenset(), True)
    ):
        yield


def _films(conn, count: int) -> MagicMock:
    """*count* films, each with its own Radarr entry, and a Radarr client that has them all."""
    entries = {}
    for number in range(1, count + 1):
        folder = f"/media/movies/Film {number} (2020)"
        tracked = [{"path": f"{folder}/Film {number} (2020).mkv", "size": 1000 + number}]
        insert_media_item(
            conn,
            id=f"m{number}",
            title=f"Film {number}",
            media_type="movie",
            plex_rating_key=f"rk{number}",
            file_path=tracked[0]["path"],
            file_size_bytes=1000 + number,
            radarr_id=number,
        )
        conn.execute(
            "UPDATE media_items SET tmdb_id = ?, tracked_files = ?, year = 2020 WHERE id = ?",
            (500 + number, json.dumps(tracked), f"m{number}"),
        )
        entries[number] = {
            "id": number,
            "tmdbId": 500 + number,
            "path": f"/movies/Film {number} (2020)",
            "hasFile": True,
            "movieFile": {"relativePath": f"Film {number} (2020).mkv", "size": 1000 + number},
        }
    conn.commit()
    radarr = MagicMock()
    radarr.get_movie_by_id.side_effect = lambda radarr_id: entries[radarr_id]
    return radarr


def _confirm(conn, radarr, ids, *, digest=None, role="admin", **kwargs):
    options = {
        "user": "admin",
        "role": role,
        "via": "test",
        "reauthed": False,
        "even_if_playing": False,
        "secret_key": SECRET,
        **kwargs,
    }
    with patch.object(deletion, "build_radarr_from_db", return_value=radarr):
        return delete_confirm(conn, DeletePlan(ids=tuple(ids), digest=digest), **options)


def _preview(conn, ids, **kwargs):
    options = {
        "user": "admin",
        "role": "admin",
        "reauthed": False,
        "secret_key": SECRET,
        **kwargs,
    }
    return delete_preview(conn, ids, [], **options)


def _exists(conn, media_id: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM media_items WHERE id = ?", (media_id,)).fetchone() is not None
    )


def test_a_preview_describes_the_title_and_the_bytes_and_deletes_nothing(conn):
    _films(conn, 1)

    preview = _preview(conn, ["m1"])

    assert preview.titles == [{"name": "Film 1", "year": 2020, "kind": "movie", "seasons": []}]
    assert preview.bytes_freed == 1001
    assert not (preview.kept or preview.playing_now or preview.deletion_running)
    assert preview.allowance_left == 3
    assert _exists(conn, "m1")


def test_a_preview_flags_a_kept_title_and_a_confirm_refuses_it(conn):
    radarr = _films(conn, 1)
    insert_scheduled_action(conn, media_item_id="m1", action="protected_forever", token="tok")

    preview = _preview(conn, ["m1"])
    with pytest.raises(DeleteRefused) as refused:
        _confirm(conn, radarr, ["m1"])

    assert preview.kept
    assert refused.value.error == "kept"
    assert _exists(conn, "m1")
    radarr.delete_movie.assert_not_called()


def test_a_viewer_can_neither_preview_nor_delete(conn):
    radarr = _films(conn, 1)

    with pytest.raises(DeleteRefused) as seen:
        _preview(conn, ["m1"], role="viewer")
    with pytest.raises(DeleteRefused) as refused:
        _confirm(conn, radarr, ["m1"], role="viewer")

    assert seen.value.status == refused.value.status == 403
    assert _exists(conn, "m1")
    radarr.delete_movie.assert_not_called()


def test_an_unknown_id_is_forbidden_not_missing(conn):
    with pytest.raises(DeleteRefused) as refused:
        _preview(conn, ["nope"])

    assert (refused.value.status, refused.value.error) == (403, "forbidden")


def test_a_title_playing_now_is_not_deleted_without_a_yes(conn):
    radarr = _films(conn, 1)
    playing = PlayingNow(frozenset({"m1"}), frozenset(), True)

    with patch.object(deletion, "playing_now", return_value=playing):
        with pytest.raises(DeleteRefused) as refused:
            _confirm(conn, radarr, ["m1"])
        assert refused.value.error == "playing"
        assert _exists(conn, "m1")
        radarr.delete_movie.assert_not_called()

        result = _confirm(conn, radarr, ["m1"], even_if_playing=True)

    assert result.ids == ["m1"]
    assert not _exists(conn, "m1")


def test_a_plan_whose_state_moved_since_the_preview_is_refused(conn):
    radarr = _films(conn, 1)
    plan = _preview(conn, ["m1"]).plan
    conn.execute("UPDATE media_items SET file_size_bytes = 5 WHERE id = 'm1'")
    conn.commit()

    with pytest.raises(DeleteRefused) as refused:
        _confirm(conn, radarr, plan.ids, digest=plan.digest)

    assert refused.value.error == "plan_changed"
    assert _exists(conn, "m1")
    radarr.delete_movie.assert_not_called()


def test_a_confirmed_plan_deletes_through_radarr_and_audits(conn):
    radarr = _films(conn, 1)
    plan = _preview(conn, ["m1"]).plan

    result = _confirm(conn, radarr, plan.ids, digest=plan.digest)

    assert result.ids == ["m1"]
    radarr.delete_movie.assert_called_once_with(1)
    assert not _exists(conn, "m1")
    assert conn.execute("SELECT 1 FROM audit_log WHERE action = 'deleted'").fetchone()


def test_the_per_user_allowance_stops_a_fourth_title_without_a_recent_password(conn):
    radarr = _films(conn, 4)
    for number in (1, 2, 3):
        _confirm(conn, radarr, [f"m{number}"], per_user=True)

    with pytest.raises(DeleteRefused) as refused:
        _preview(conn, ["m4"], per_user=True)
    assert refused.value.error == "reauth_required"
    with pytest.raises(DeleteRefused) as refused:
        _confirm(conn, radarr, ["m4"], per_user=True)

    assert refused.value.error == "reauth_required"
    assert refused.value.extra["reauth_required"] is True
    assert _exists(conn, "m4")
    # A password entered lately lets the fourth through, and does not count.
    assert _confirm(conn, radarr, ["m4"], per_user=True, reauthed=True).ids == ["m4"]


def test_the_per_user_count_follows_the_user_not_the_session(conn):
    radarr = _films(conn, 4)
    for number in (1, 2, 3):
        _confirm(conn, radarr, [f"m{number}"], per_user=True, session_key=f"s{number}")

    with pytest.raises(DeleteRefused):
        _confirm(conn, radarr, ["m4"], per_user=True, session_key="s4")


def test_the_web_count_stays_per_session(conn):
    radarr = _films(conn, 4)
    for number in (1, 2, 3):
        _confirm(conn, radarr, [f"m{number}"], session_key="session-a")

    with pytest.raises(DeleteRefused) as refused:
        _confirm(conn, radarr, ["m4"], session_key="session-a")
    assert refused.value.error == "reauth_required"
    # Another session of the same admin has its own count, as on the web.
    assert _confirm(conn, radarr, ["m4"], session_key="session-b").ids == ["m4"]


def test_a_confirm_that_deletes_nothing_gives_its_allowance_back(conn):
    radarr = _films(conn, 1)
    insert_scheduled_action(conn, media_item_id="m1", action="protected_forever", token="tok")

    for _ in range(5):
        with pytest.raises(DeleteRefused) as refused:
            _confirm(conn, radarr, ["m1"], per_user=True)
        assert refused.value.error == "kept"

    assert _preview(conn, ["m1"], per_user=True).allowance_left == 3


def _two_slots_left(conn) -> MagicMock:
    radarr = _films(conn, 4)
    _confirm(conn, radarr, ["m4"], per_user=True)
    return radarr


def test_a_batch_bigger_than_the_slots_left_is_refused_at_preview_with_the_numbers(conn):
    _two_slots_left(conn)

    with pytest.raises(DeleteRefused) as refused:
        _preview(conn, ["m1", "m2", "m3"], per_user=True, batch=True)

    assert refused.value.error == "reauth_required"
    assert refused.value.extra["reauth_required"] is True
    assert refused.value.extra["allowance_left"] == 2
    assert refused.value.extra["titles_needed"] == 3
    assert _preview(conn, ["m1", "m2"], per_user=True, batch=True).allowance_left == 2


def test_a_recent_password_lets_a_batch_past_the_allowance_at_preview(conn):
    _two_slots_left(conn)

    preview = _preview(conn, ["m1", "m2", "m3"], per_user=True, batch=True, reauthed=True)

    assert [each["name"] for each in preview.titles] == ["Film 1", "Film 2", "Film 3"]
    assert preview.allowance_left == 2


def test_a_batch_bigger_than_the_slots_left_deletes_nothing_and_uses_no_slot(conn):
    radarr = _two_slots_left(conn)

    with pytest.raises(DeleteRefused) as refused:
        _confirm(conn, radarr, ["m1", "m2", "m3"], per_user=True, batch=True)

    assert refused.value.error == "reauth_required"
    assert all(_exists(conn, f"m{number}") for number in (1, 2, 3))
    assert _preview(conn, ["m1"], per_user=True).allowance_left == 2
    # The same plan goes through once the password has been entered again.
    result = _confirm(conn, radarr, ["m1", "m2", "m3"], per_user=True, batch=True, reauthed=True)
    assert result.ids == ["m1", "m2", "m3"]


def test_each_title_of_a_batch_uses_a_slot(conn):
    radarr = _films(conn, 3)

    _confirm(conn, radarr, ["m1", "m2"], per_user=True, batch=True)

    assert _preview(conn, ["m3"], per_user=True).allowance_left == 1


def test_each_title_of_a_batch_counts_against_the_delete_rate_limit(conn):
    radarr = _films(conn, 3)
    limiter = deletion._DELETE_LIMITER
    before = limiter.remaining("admin")

    _confirm(conn, radarr, ["m1", "m2", "m3"], per_user=True, batch=True, reauthed=True)

    assert limiter.remaining("admin") == before - 3


def test_a_batch_wider_than_the_rate_limit_deletes_nothing_and_keeps_its_slots(conn):
    radarr = _films(conn, 3)
    limiter = deletion._DELETE_LIMITER
    while limiter.remaining("admin") > 2:
        limiter.reserve("admin")

    with pytest.raises(DeleteRefused) as refused:
        _confirm(conn, radarr, ["m1", "m2", "m3"], per_user=True, batch=True, reauthed=True)

    assert refused.value.error == "too_many_requests"
    assert all(_exists(conn, f"m{number}") for number in (1, 2, 3))
    assert limiter.remaining("admin") == 2


def test_a_season_delete_still_counts_once_against_the_rate_limit(conn):
    radarr = _films(conn, 1)
    limiter = deletion._DELETE_LIMITER
    before = limiter.remaining("admin")

    _confirm(conn, radarr, ["m1"])

    assert limiter.remaining("admin") == before - 1


def test_the_before_step_runs_only_once_the_last_check_has_passed(conn):
    radarr = _films(conn, 1)
    spent = []

    with pytest.raises(DeleteRefused) as refused:
        _confirm(conn, radarr, ["m1"], digest="stale", before=lambda: spent.append(1))
    assert refused.value.error == "plan_changed" and spent == []

    playing = PlayingNow(frozenset({"m1"}), frozenset(), True)
    with (
        patch.object(deletion, "playing_now", return_value=playing),
        pytest.raises(DeleteRefused) as refused,
    ):
        _confirm(conn, radarr, ["m1"], before=lambda: spent.append(1))
    assert refused.value.error == "playing" and spent == []

    _confirm(conn, radarr, ["m1"], before=lambda: spent.append(radarr.delete_movie.call_count))
    assert spent == [0] and not _exists(conn, "m1")


def test_without_batch_a_plan_stays_one_title(conn):
    radarr = _films(conn, 2)

    with pytest.raises(DeleteRefused, match="same show"):
        _confirm(conn, radarr, ["m1", "m2"])
    with pytest.raises(DeleteRefused, match="same show"):
        _preview(conn, ["m1", "m2"])


def test_reading_the_allowance_does_not_use_it_up(conn, monkeypatch):
    _films(conn, 1)
    limiter = deletion._USER_DELETES_WITHOUT_PASSWORD
    taken = []
    original = limiter.reserve
    monkeypatch.setattr(limiter, "reserve", lambda key: taken.append(key) or original(key))

    assert _preview(conn, ["m1"], per_user=True).allowance_left == 3

    assert taken == []
    assert limiter.remaining("admin") == 3


def test_a_batch_that_stops_part_way_gives_back_the_slots_of_the_titles_it_never_reached(conn):
    radarr = _films(conn, 3)
    radarr.delete_movie.side_effect = [None, RuntimeError("down")]

    with pytest.raises(Exception):  # noqa: B017 - only the slots matter here
        _confirm(conn, radarr, ["m1", "m2", "m3"], per_user=True, batch=True)

    # m1 and m2 were sent, so they keep their slots; m3 was never reached.
    assert _preview(conn, ["m3"], per_user=True).allowance_left == 1


def test_the_password_refusal_keeps_its_message_and_says_the_numbers_in_a_detail(conn):
    _two_slots_left(conn)

    with pytest.raises(DeleteRefused) as refused:
        _preview(conn, ["m1", "m2", "m3"], per_user=True, batch=True)
    assert refused.value.message == "Enter your password again to go on deleting."
    assert refused.value.extra["detail"] == "3 titles would use 3 of the 2 deletes left today."

    deletion._USER_DELETES_WITHOUT_PASSWORD.reserve("admin")
    with pytest.raises(DeleteRefused) as refused:
        _preview(conn, ["m1", "m2"], per_user=True, batch=True)
    assert refused.value.extra["detail"] == "2 titles would use 2 of the 1 delete left today."


def test_an_empty_plan_is_refused_not_a_crash(conn):
    radarr = _films(conn, 1)

    with pytest.raises(DeleteRefused):
        _confirm(conn, radarr, [], batch=True)
    with pytest.raises(DeleteRefused):
        _preview(conn, [], batch=True)


def test_a_batch_of_films_names_each_film_and_says_radarr_not_sonarr(conn):
    radarr = _films(conn, 2)

    done = _confirm(conn, radarr, ["m1", "m2"], per_user=True, batch=True)

    assert done.message == "Deleted 2 titles through Radarr: Film 1, Film 2."


def _snapshot(title, media_type, season=None, show_key=None):
    return MediaDeleteSnapshot(
        title=title,
        media_type=media_type,
        file_path=None,
        file_size_bytes=None,
        radarr_id=None,
        sonarr_id=None,
        season_number=season,
        plex_rating_key=None,
        show_rating_key=show_key,
        tmdb_id=None,
        tvdb_id=None,
        tracked_files=None,
    )


def test_a_mixed_batch_says_which_service_took_each_title_and_which_seasons():
    done = [
        _snapshot("Film 1", "movie"),
        _snapshot("Adventure Time", "tv_season", 1, "9"),
        _snapshot("Adventure Time", "tv_season", 2, "9"),
        _snapshot("Film 2", "movie"),
    ]

    assert deletion._batch_summary(done) == (
        "Deleted 3 titles: Film 1, Film 2 through Radarr; "
        "Adventure Time (seasons 1, 2) through Sonarr."
    )


def test_a_batch_of_shows_names_them_with_their_seasons_through_sonarr():
    done = [_snapshot("Show A", "tv_season", 3, "1"), _snapshot("Show B", "tv_season", 1, "2")]

    assert deletion._batch_summary(done) == (
        "Deleted 2 titles through Sonarr: Show A (season 3), Show B (season 1)."
    )


def test_a_before_step_that_fails_gives_the_rate_limit_slots_back(conn):
    radarr = _films(conn, 2)
    limiter = deletion._DELETE_LIMITER
    before = limiter.remaining("admin")

    def spent():
        raise RuntimeError("the code was spent meanwhile")

    with pytest.raises(RuntimeError):
        _confirm(conn, radarr, ["m1", "m2"], per_user=True, batch=True, reauthed=True, before=spent)

    assert limiter.remaining("admin") == before
    assert _exists(conn, "m1") and _exists(conn, "m2")
