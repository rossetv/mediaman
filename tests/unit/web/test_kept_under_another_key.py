"""A title kept under another of its keys: the delete refuses it, its page says it is kept, and
Stop keeping ends that keep."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.media_actions import deletion as delete_route
from mediaman.shared.audit import log_audit
from mediaman.web.routes import kept
from mediaman.web.routes.library_api import router as library_api_router
from mediaman.web.routes.watch import library_row_api, title_admin
from tests.helpers.factories import insert_kept_show, insert_scheduled_action, insert_settings
from tests.unit.web.test_library_mutations import (
    _insert_movie,
    _insert_tv_season,
    _row_exists,
    _with_a_library,  # noqa: F401
    library,  # noqa: F401
)

# The title page takes only numbers for keys.
FILM, COPY = "101", "102"
SHOW, OTHER_SHOW = "700", "800"
S1, S2, OTHER = "201", "202", "203"


@pytest.fixture(autouse=True)
def _nothing_plays(library):  # noqa: F811
    nothing = PlayingNow(frozenset(), frozenset(), True)
    with patch.object(delete_route, "playing_now", return_value=nothing):
        yield


@pytest.fixture
def client(app_factory, authed_client, conn):
    insert_settings(conn, plex_libraries='["1"]', eviction_mode="on")
    app = app_factory(
        library_api_router, kept.router, title_admin.router, library_row_api.router, conn=conn
    )
    return authed_client(app, conn)


def _keep(conn, media_id: str) -> None:
    insert_scheduled_action(
        conn, media_item_id=media_id, action="protected_forever", token=f"tok-{media_id}"
    )


def _film_kept_elsewhere(conn) -> None:
    _insert_movie(conn, FILM)
    _insert_movie(conn, COPY)
    _keep(conn, COPY)


def _season_kept_elsewhere(conn, by: str, seasons: int = 1) -> None:
    """*seasons* of a show, the last of which another key of the show keeps, by its season's
    own keep or by the show's."""
    for number, media_id in enumerate((S1, S2)[:seasons], start=1):
        _insert_tv_season(conn, media_id, season=number, show_rating_key=SHOW)
    _insert_tv_season(conn, OTHER, season=seasons, show_rating_key=OTHER_SHOW)
    if by == "season":
        _keep(conn, OTHER)
    else:
        insert_kept_show(conn, show_rating_key=OTHER_SHOW, action="protected_forever")


def _facts(client, ref: str) -> dict:
    return client.get(f"/api/watch/admin/title/{ref}").json()


def _stop_keeping(client, ref: str, season_id: str | None = None) -> None:
    """Send what the page's Stop keeping sends: the keep as the page read it."""
    if season_id is None:
        read = _facts(client, ref)["actions"]["keep_wrapper"]["keep"]
        media_id = ref.removeprefix("movie-")
    else:
        rk = ref.removeprefix("show-")
        seasons = client.get(f"/api/show/{rk}/seasons").json()["seasons"]
        read = next(s["keep"] for s in seasons if s["id"] == season_id)
        media_id = season_id
    answer = client.post(f"/api/media/{media_id}/unprotect", json={"read": read})
    assert answer.status_code == 200, answer.json()


def test_a_film_kept_under_another_key_is_not_deleted(client, conn):
    _film_kept_elsewhere(conn)

    answer = client.post(f"/api/media/{FILM}/delete")

    assert (answer.status_code, answer.json()["error"]) == (409, "kept")
    assert _row_exists(conn, FILM)


@pytest.mark.parametrize("by", ["season", "show"])
def test_a_season_kept_under_another_key_is_not_deleted(client, conn, by):
    _season_kept_elsewhere(conn, by)

    answer = client.post(f"/api/media/{S1}/delete")

    assert (answer.status_code, answer.json()["error"]) == (409, "kept")
    assert _row_exists(conn, S1)


def test_several_seasons_are_not_deleted_while_one_is_kept_under_another_key(client, conn):
    _season_kept_elsewhere(conn, "season", seasons=2)

    answer = client.post(f"/api/media/{S1}/delete", json={"seasons": [S2]})

    assert answer.json()["error"] == "kept"
    assert _row_exists(conn, S1) and _row_exists(conn, S2)


def test_the_page_of_a_film_kept_under_another_key_says_it_is_kept(client, conn):
    _film_kept_elsewhere(conn)

    facts = _facts(client, f"movie-{FILM}")

    assert facts["keep"] == {"state": "forever", "label": "Kept forever"}


@pytest.mark.parametrize("by", ["season", "show"])
def test_the_page_of_a_show_says_which_season_is_kept_under_another_key(client, conn, by):
    _season_kept_elsewhere(conn, by, seasons=2)
    # A kept show under the other key is every season's; a kept season only its own.
    kept_seasons = [1, 2] if by == "show" else [2]

    facts = _facts(client, f"show-{SHOW}")
    seasons = client.get(f"/api/show/{SHOW}/seasons").json()["seasons"]

    assert [s["number"] for s in facts["engine"]["seasons"] if s["keep"]] == kept_seasons
    assert [s["season_number"] for s in seasons if s["kept"]] == kept_seasons
    # Another copy holds it, so a delete is not said to end it.
    assert all(s["keep"]["elsewhere"] for s in seasons if s["kept"])


@pytest.mark.parametrize("by", ["season", "show"])
def test_a_season_no_longer_kept_under_another_key_is_deleted(client, conn, by):
    _season_kept_elsewhere(conn, by)

    _stop_keeping(client, f"show-{SHOW}", S1)

    assert _facts(client, f"show-{SHOW}")["keep"]["state"] == "none"
    assert client.post(f"/api/media/{S1}/delete").status_code == 200


def test_a_film_no_longer_kept_under_another_key_is_deleted(client, conn):
    _film_kept_elsewhere(conn)

    _stop_keeping(client, f"movie-{FILM}")

    assert _facts(client, f"movie-{FILM}")["keep"]["state"] == "none"
    assert client.post(f"/api/media/{FILM}/delete").status_code == 200


def test_stop_keeping_ends_the_keep_of_another_key_of_the_same_files(client, conn):
    _insert_movie(conn, FILM)
    _insert_movie(conn, COPY)
    conn.execute(
        "UPDATE media_items SET (file_path, tracked_files) = "
        "(SELECT file_path, tracked_files FROM media_items WHERE id = '101') WHERE id = '102'"
    )
    conn.commit()
    _keep(conn, COPY)

    _stop_keeping(client, f"movie-{FILM}")

    assert _facts(client, f"movie-{FILM}")["keep"]["state"] == "none"


def test_ending_a_show_keep_ends_what_another_key_keeps_of_its_seasons(client, conn):
    _season_kept_elsewhere(conn, "season")
    insert_kept_show(conn, show_rating_key=SHOW, action="protected_forever")

    shown = client.get(f"/api/show/{SHOW}/seasons").json()
    read = {"show": shown["show_kept"], "seasons": {s["id"]: s["keep"] for s in shown["seasons"]}}

    answer = client.post(f"/api/show/{SHOW}/remove", json={"read": read, "drops": [S1]})

    assert answer.status_code == 200, answer.json()
    assert client.post(f"/api/media/{S1}/delete").status_code == 200


def test_a_season_not_dropped_stays_kept_when_the_show_keep_ends(client, conn):
    _season_kept_elsewhere(conn, "show")
    insert_kept_show(conn, show_rating_key=SHOW, action="protected_forever")
    shown = client.get(f"/api/show/{SHOW}/seasons").json()
    read = {"show": shown["show_kept"], "seasons": {s["id"]: s["keep"] for s in shown["seasons"]}}

    answer = client.post(f"/api/show/{SHOW}/remove", json={"read": read, "drops": []})

    assert answer.status_code == 200, answer.json()
    assert client.post(f"/api/media/{S1}/delete").json()["error"] == "kept"


def test_the_card_of_a_film_kept_under_another_key_is_kept_and_takes_a_keep(client, conn):
    _film_kept_elsewhere(conn)
    row = f"/api/watch/library/library/row?only=id:{FILM}"

    (card,) = client.get(f"{row}&type=kept").json()["items"]
    admin = card["admin"]
    assert (admin["kept"], admin["unkeep"]) == (True, "item")
    assert admin["delete"]["keep"]["label"] == "Kept forever"
    # As the page sends it: with the keep the card showed.
    read = {f"read_{name}": value or "" for name, value in admin["keep"].items()}
    answer = client.post(f"/api/media/{FILM}/keep", data={"duration": "forever", **read})

    assert answer.status_code == 200, answer.json()


def test_stop_keeping_leaves_the_keep_of_a_show_that_may_be_another(client, conn):
    _insert_tv_season(conn, S1, show_rating_key=SHOW)
    _insert_tv_season(conn, OTHER, tvdb_id=2, show_rating_key=OTHER_SHOW)
    # Two shows in one folder, the second's files not yet known.
    conn.execute(
        "UPDATE media_items SET tracked_files = NULL, show_title = 'Another Show', file_path ="
        " (SELECT file_path FROM media_items WHERE id = ?) WHERE id = ?",
        (S1, OTHER),
    )
    conn.commit()
    _keep(conn, OTHER)
    assert client.post(f"/api/media/{S1}/delete").json()["error"] == "kept"

    _stop_keeping(client, f"show-{SHOW}", S1)

    keeps = conn.execute("SELECT media_item_id FROM scheduled_actions").fetchall()
    assert [r["media_item_id"] for r in keeps] == [OTHER]
    assert client.post(f"/api/media/{S1}/delete").status_code == 200


def test_a_show_keep_given_again_after_a_stop_holds_the_season(client, conn):
    _season_kept_elsewhere(conn, "show")
    _stop_keeping(client, f"show-{SHOW}", S1)
    # A keep lengthened by a scan keeps its first date; only the history says it came again.
    log_audit(conn, OTHER_SHOW, "kept_show", "Show kept again")
    conn.commit()

    answer = client.post(f"/api/media/{S1}/delete")

    assert answer.json().get("error") == "kept"
