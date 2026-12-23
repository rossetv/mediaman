"""What Replace on a show's one question, and then Keep on the row of what is being replaced,
leave behind: the answer is taken back, and never settled for good by the row."""

from __future__ import annotations

# The fixtures of the routes' tests, which pytest finds by their names.
# ruff: noqa: F811
from mediaman.domain.engine.library import store
from tests.unit.web.test_engine_media_routes import (  # noqa: F401
    NOW,
    REVIEW,
    _answer,
    _say,
    api,
    two_shows,
)


def _row(api):
    [row] = api.get(REVIEW).json()["others"]
    return row


def test_keep_on_a_row_takes_the_replacement_back_and_the_show_is_asked_about_again(
    api, conn, two_shows
):
    assert _say(api, "replace", of="theirs").status_code == 200

    got = _answer(api, _row(api)["file_id"], replace=False)

    assert got.status_code == 200
    after = api.get(REVIEW).json()
    [asked] = after["shows"]
    assert (asked["theirs"], asked["replacing"], asked["kept"]) == (3, 0, 0)
    assert asked["move"]["files"] == 3
    assert after["others"] == []


def test_only_the_wanted_files_are_replaced_and_the_rest_stay_asked_about(api, conn, two_shows):
    conn.execute(
        "UPDATE engine_episodes SET monitored = 0 WHERE series_id = 1 AND episode_number = 3"
    )
    conn.commit()
    [asked] = api.get(REVIEW).json()["shows"]
    assert asked["replace"]["theirs"]["downloads"] == 2

    assert _say(api, "replace", of="theirs").status_code == 200

    [asked] = api.get(REVIEW).json()["shows"]
    assert (asked["theirs"], asked["replacing"]) == (1, 2)
    assert _row(api)["episodes"] == 2


def test_a_file_its_new_copy_has_replaced_stays_replaced(api, conn, two_shows):
    assert _say(api, "replace", of="theirs").status_code == 200
    [episode] = conn.execute(
        "SELECT id FROM engine_episodes WHERE series_id = 1 AND episode_number = 1"
    ).fetchone()
    new = store.add_episode_file(conn, [episode], "new.mkv", NOW)

    assert _answer(api, _row(api)["file_id"], replace=False).status_code == 200

    [asked] = api.get(REVIEW).json()["shows"]
    assert (asked["theirs"], asked["replacing"]) == (2, 0)
    held = conn.execute("SELECT file_id FROM engine_episodes WHERE id = ?", (episode,)).fetchone()
    assert held[0] == new
