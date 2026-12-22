"""An install still on Sonarr or Radarr deletes nothing until its library was brought in."""

from __future__ import annotations

import pytest

from mediaman.domain.media_actions.deletion import DeleteRefused, delete_preview
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.audit import security_event
from tests.helpers.factories import insert_settings


def _saved(conn):
    insert_settings(conn, sonarr_url="http://sonarr", sonarr_api_key="k")


def _title_brought_across(conn):
    conn.execute(
        "INSERT INTO arr_id_map (service, arr_kind, arr_id, engine_id)"
        " VALUES ('sonarr', 'series', 1, 1)"
    )
    conn.commit()


def _move(conn, **detail):
    security_event(conn, event="migrate.arr_applied", actor="cli", detail=detail)


@pytest.mark.parametrize(
    ("steps", "waiting"),
    [
        ([], False),
        ([_saved], True),
        ([_saved, _title_brought_across], False),
        ([_saved, _move], False),
        ([_saved, _title_brought_across, lambda c: _move(c, failed=True)], True),
        ([_saved, _move, lambda c: _move(c, failed=True)], False),
    ],
)
def test_the_library_is_waiting_only_while_an_app_is_saved_and_no_move_finished(
    conn, steps, waiting
):
    for step in steps:
        step(conn)

    assert library_still_in_arr(conn) is waiting


def test_a_delete_by_hand_is_refused_and_says_to_bring_the_library_in(conn):
    _saved(conn)

    with pytest.raises(DeleteRefused) as refused:
        delete_preview(conn, ["m1"], [], user="amy", role="admin", reauthed=True, secret_key="k")

    assert refused.value.error == "library_not_moved_in"
    assert "Settings" in str(refused.value.message)
