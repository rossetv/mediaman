"""People who watch a title together on a TV they are both paired with: a play of it there saves
its place for each of them, and for nobody else."""

# The fixtures of test_tv are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import sqlite3

import pytest

from mediaman.core.time import now_utc
from mediaman.services.tv.players import WITH_ASK_SECONDS
from mediaman.web.repository import watch_together as together
from mediaman.web.repository.watch_progress import (
    MarkTarget,
    get_progress,
    mark_watched,
    unmark_watched,
)
from mediaman.web.routes import tv as tv_routes
from tests.unit.web.test_tv import (  # noqa: F401
    Tv,
    _command,
    _play,
    _tv_of,
    amy,
    app,
    bob,
    clock,
    home,
    lookups,
    person,
    plex,
    tv,
)


@pytest.fixture
def shared(tv, home, bob):
    """Amy's TV, which Bob joined: its id."""
    tv.pair(bob)
    return home


def _with(person, tv_id, name, on=True, play_id=None):
    play_id = play_id or _tv_of(person, tv_id)["play"]["play_id"]
    body = {"play_id": play_id, "person": name, "on": on}
    return person.post(f"/api/tvs/{tv_id}/together", json=body)


def _copy(person, tv_id, name):
    body = {"play_id": _tv_of(person, tv_id)["play"]["play_id"], "person": name}
    return person.post(f"/api/tvs/{tv_id}/together/copy", json=body)


def _place(conn, name, key="101"):
    row = get_progress(conn, name, [key]).get(key)
    return None if row is None else row.position_s


def _events(conn, prefix="sec:tv.together"):
    rows = conn.execute("SELECT action, actor FROM audit_log ORDER BY id").fetchall()
    return [(row["action"], row["actor"]) for row in rows if row["action"].startswith(prefix)]


# ── saving for both ──


def test_a_play_saves_its_place_for_its_own_person_alone_until_someone_watches_too(
    tv, shared, amy, bob, conn
):
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    _command(amy, shared, "stop")
    assert (_place(conn, "amy"), _place(conn, "bob")) == (70, None)


def test_whoever_is_ticked_has_the_place_from_then_on(tv, shared, amy, bob, conn):
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    answer = _with(amy, shared, "bob")
    assert answer.status_code == 200, answer.text
    # Where it is as they are added, though the play has saved nothing yet.
    assert _place(conn, "bob") == 70
    tv.poll("playing", 400, 400)
    _command(bob, shared, "stop")
    assert (_place(conn, "amy"), _place(conn, "bob")) == (400, 400)


def test_a_play_that_counts_as_a_watch_counts_for_both(tv, shared, amy, bob, conn, clock):
    _play(amy, shared)
    _with(amy, shared, "bob")
    for played in range(10, 310, 10):
        clock.now += 10
        tv.poll("playing", 5500 + played, played)
    _command(amy, shared, "stop")
    rows = conn.execute(
        "SELECT username, watched, credited_at IS NOT NULL FROM watch_progress ORDER BY username"
    ).fetchall()
    assert [tuple(row) for row in rows] == [("amy", 1, 1), ("bob", 1, 1)]


def test_it_holds_for_every_later_episode_of_the_show_and_for_no_other_title(
    tv, shared, amy, bob, conn
):
    _play(amy, shared, "503")
    _with(amy, shared, "bob")
    tv.poll("playing", 600, 600)
    assert _play(amy, shared, "504").status_code == 200
    assert _tv_of(amy, shared)["play"]["together"] == ["bob"]
    tv.poll("playing", 90, 90)
    assert _play(amy, shared, "101").status_code == 200
    assert _tv_of(amy, shared)["play"]["together"] == []
    tv.poll("playing", 50, 50)
    _command(amy, shared, "stop")
    assert (_place(conn, "bob", "503"), _place(conn, "bob", "504")) == (600, 90)
    assert (_place(conn, "amy", "101"), _place(conn, "bob", "101")) == (50, None)


def test_the_other_persons_play_of_it_saves_for_both_as_well(tv, shared, amy, bob, conn):
    _play(amy, shared)
    _with(amy, shared, "bob")
    _command(amy, shared, "stop")
    assert _play(bob, shared, position_s=0).status_code == 200
    play = _tv_of(bob, shared)["play"]
    assert (play["mine"], play["together"]) == (True, ["amy"])
    tv.poll("playing", 900, 900)
    _command(bob, shared, "stop")
    assert (_place(conn, "amy"), _place(conn, "bob")) == (900, 900)


def test_a_tv_only_one_of_them_is_paired_with_saves_for_that_one_alone(
    app, tv, shared, amy, bob, conn
):
    _play(amy, shared)
    _with(amy, shared, "bob")
    tv.poll("playing", 70, 70)
    _command(amy, shared, "stop")
    hers = Tv(app)
    bedroom = hers.pair(amy, name="Bedroom")
    assert _play(amy, bedroom, position_s=0).status_code == 200
    assert _tv_of(amy, bedroom)["play"]["together"] == []
    hers.poll("playing", 2000, 2000)
    _command(amy, bedroom, "stop")
    assert (_place(conn, "amy"), _place(conn, "bob")) == (2000, 70)


def test_someone_who_left_the_tv_gets_nothing_more(tv, shared, amy, bob, conn):
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    _with(amy, shared, "bob")
    assert bob.delete(f"/api/tvs/{shared}").status_code == 200
    assert _tv_of(amy, shared)["play"]["together"] == []
    tv.poll("playing", 400, 400)
    _command(amy, shared, "stop")
    assert (_place(conn, "amy"), _place(conn, "bob")) == (400, 70)


def test_a_place_that_cannot_be_saved_for_the_other_still_saves_for_the_plays_own_person(
    tv, shared, amy, bob, conn, monkeypatch
):
    _play(amy, shared)
    _with(amy, shared, "bob")

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(tv_routes, "save_for_other", locked)
    tv.poll("playing", 400, 400)
    _command(amy, shared, "stop")
    assert _place(conn, "amy") == 400


def test_a_paused_tv_left_on_does_not_undo_what_the_other_marked_meanwhile(
    tv, shared, amy, bob, conn, clock
):
    _play(amy, shared)
    _with(amy, shared, "bob")
    clock.now += 11
    tv.poll("paused", 400, 400)
    mark_watched(conn, "bob", [MarkTarget("101", "101", None, 6000)], now_utc())
    clock.now += 11
    tv.poll("paused", 400, 400)
    assert get_progress(conn, "bob", ["101"])["101"].watched is True


def test_a_paused_tv_left_on_does_not_mark_again_what_the_other_took_their_mark_from(
    tv, shared, amy, bob, conn, clock
):
    _play(amy, shared)
    _with(amy, shared, "bob")
    for at in (5800, 5900):
        clock.now += 11
        tv.poll("playing", at, at)
    clock.now += 11
    tv.poll("paused", 5900, 5900)
    assert get_progress(conn, "bob", ["101"])["101"].watched is True
    unmark_watched(conn, "bob", "movie", "101")
    clock.now += 11
    tv.poll("paused", 5900, 5900)
    assert get_progress(conn, "bob", ["101"])["101"].watched is False
    # Once it plays on, it is theirs again.
    clock.now += 11
    tv.poll("playing", 5911, 5911)
    assert get_progress(conn, "bob", ["101"])["101"].watched is True


# ── who may say so ──


def test_someone_else_on_the_tv_can_say_they_watch_it_too(tv, shared, amy, bob, conn):
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    assert _tv_of(bob, shared)["play"]["joined"] is False
    answer = _with(bob, shared, "bob")
    assert answer.status_code == 200, answer.text
    assert (answer.json()["tv"]["play"]["joined"], answer.json()["offer"]) == (True, False)
    assert _tv_of(amy, shared)["play"]["together"] == ["bob"]
    assert _place(conn, "bob") == 70


def test_nobody_adds_a_third_person_to_someone_elses_play(tv, shared, amy, bob, person, conn):
    cat = person("cat")
    tv.pair(cat)
    _play(amy, shared)
    assert _with(bob, shared, "cat").status_code == 403
    assert _with(amy, shared, "cat").status_code == 200
    assert _tv_of(bob, shared)["play"]["together"] == ["cat"]


def test_only_the_tvs_people_are_added_and_only_by_its_people(tv, shared, amy, bob, person, conn):
    cat = person("cat")
    _play(amy, shared)
    play_id = _tv_of(amy, shared)["play"]["play_id"]
    assert _with(amy, shared, "cat").status_code == 404
    assert _with(amy, shared, "nobody").status_code == 404
    assert _with(amy, shared, "amy").status_code == 404
    assert _with(cat, shared, "cat", play_id=play_id).status_code == 404
    assert conn.execute("SELECT count(*) FROM watch_together").fetchone()[0] == 0


def test_nothing_is_said_of_a_play_that_is_over_or_another(tv, shared, amy, bob):
    _play(amy, shared)
    old = _tv_of(amy, shared)["play"]["play_id"]
    _play(amy, shared, "503")
    assert _with(amy, shared, "bob", play_id=old).status_code == 409
    _command(amy, shared, "stop")
    assert _with(amy, shared, "bob", play_id=old).status_code == 409


def test_a_body_with_anything_else_in_it_is_refused(tv, shared, amy, bob):
    _play(amy, shared)
    play_id = _tv_of(amy, shared)["play"]["play_id"]
    body = {"play_id": play_id, "person": "bob", "on": True, "title": "9"}
    assert amy.post(f"/api/tvs/{shared}/together", json=body).status_code == 422
    body = {"play_id": play_id, "person": "bob", "on": "yes"}
    assert amy.post(f"/api/tvs/{shared}/together", json=body).status_code == 422


# ── ending it ──


@pytest.mark.parametrize("who", ["amy", "bob"])
def test_either_of_them_ends_it_and_what_was_saved_stays(tv, shared, amy, bob, conn, who):
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    _with(amy, shared, "bob")
    ender = amy if who == "amy" else bob
    answer = _with(ender, shared, "bob", on=False)
    assert answer.status_code == 200, answer.text
    assert _tv_of(amy, shared)["play"]["together"] == []
    assert _tv_of(bob, shared)["play"]["joined"] is False
    tv.poll("playing", 400, 400)
    _command(amy, shared, "stop")
    assert (_place(conn, "amy"), _place(conn, "bob")) == (400, 70)


def test_three_watch_as_one_group_and_one_who_leaves_it_leaves_them_all(
    tv, shared, amy, bob, person, conn
):
    cat = person("cat")
    tv.pair(cat)
    _play(amy, shared)
    _with(amy, shared, "bob")
    _with(cat, shared, "cat")
    assert _tv_of(amy, shared)["play"]["together"] == ["bob", "cat"]
    assert _tv_of(bob, shared)["play"]["together"] == ["cat"]
    _command(amy, shared, "stop")
    # Bob's play of it is Cat's too, though it was Amy each of them joined.
    _play(bob, shared, position_s=0)
    assert _tv_of(bob, shared)["play"]["together"] == ["amy", "cat"]
    assert _with(cat, shared, "cat", on=False).status_code == 200
    assert _tv_of(bob, shared)["play"]["together"] == ["amy"]
    tv.poll("playing", 300, 300)
    _command(bob, shared, "stop")
    assert (_place(conn, "amy"), _place(conn, "bob"), _place(conn, "cat")) == (300, 300, 0)


def test_ending_it_for_one_who_does_not_watch_it_with_them_ends_nothing_of_theirs(
    tv, shared, amy, bob, person, conn
):
    cat = person("cat")
    tv.pair(cat)
    _play(amy, shared)
    _with(amy, shared, "cat")
    [(title, _amy_id, cat_id)] = [
        tuple(r)[:3] for r in conn.execute("SELECT title_key, user_id, with_id FROM watch_together")
    ]
    bob_id = conn.execute("SELECT id FROM admin_users WHERE username = 'bob'").fetchone()[0]
    with conn:
        conn.execute(
            "INSERT INTO watch_together VALUES (?, ?, ?, '2026')",
            (title, min(bob_id, cat_id), max(bob_id, cat_id)),
        )
    before = _events(conn)

    # Bob watches it with Cat, not with Amy: Amy ends nothing between those two, nor Bob by
    # leaving a play of hers he never joined.
    assert _with(amy, shared, "bob", on=False).status_code == 200
    assert _with(bob, shared, "bob", on=False).status_code == 200
    assert conn.execute("SELECT count(*) FROM watch_together").fetchone()[0] == 2
    assert _events(conn) == before


# ── earlier episodes ──


def _seen(conn, name, *keys):
    targets = [MarkTarget(key, "8", "9", 2880) for key in keys]
    mark_watched(conn, name, targets, now_utc())


def test_whoever_started_a_show_is_offered_to_give_its_earlier_episodes_and_gives_them(
    tv, shared, amy, bob, conn
):
    _seen(conn, "amy", "501", "502")
    _play(amy, shared, "503")
    tv.poll("playing", 600, 600)
    assert _with(amy, shared, "bob").json()["offer"] is True
    assert get_progress(conn, "bob", ["501", "502"]) == {}
    answer = _copy(amy, shared, "bob")
    assert answer.status_code == 200 and "copied" not in answer.json()
    theirs = get_progress(conn, "bob", ["501", "502", "503"])
    assert [(key, row.watched, row.played) for key, row in sorted(theirs.items())] == [
        ("501", True, False),
        ("502", True, False),
        ("503", False, True),
    ]
    credited = (
        "SELECT count(*) FROM watch_progress WHERE username = 'bob' AND credited_at IS NOT NULL"
    )
    assert conn.execute(credited).fetchone()[0] == 0


def test_nothing_is_offered_with_nothing_to_give_nor_of_a_film(tv, shared, amy, bob, conn):
    _play(amy, shared, "503")
    assert _with(amy, shared, "bob").json()["offer"] is False
    _command(amy, shared, "stop")
    _play(amy, shared)
    assert _with(amy, shared, "bob").json()["offer"] is False
    assert _copy(amy, shared, "bob").status_code == 404


def test_neither_the_offer_nor_the_gift_tells_what_the_other_has_seen(tv, shared, amy, bob, conn):
    """What Bob has seen is not Amy's to learn by offering him hers, one episode at a time."""
    _seen(conn, "amy", "501", "502")
    _play(amy, shared, "503")
    unseen = _with(amy, shared, "bob").json()["offer"], _copy(amy, shared, "bob").json()
    _with(amy, shared, "bob", on=False)
    # Now Bob has seen them all.
    seen = _with(amy, shared, "bob").json()["offer"], _copy(amy, shared, "bob").json()
    assert unseen == seen == (True, seen[1])


def test_nobody_takes_anothers_earlier_episodes(tv, shared, amy, bob, conn):
    _seen(conn, "amy", "501", "502")
    _play(amy, shared, "503")
    assert _with(bob, shared, "bob").json()["offer"] is False
    assert _copy(bob, shared, "bob").status_code == 403
    assert _copy(bob, shared, "amy").status_code == 404
    assert get_progress(conn, "bob", ["501", "502"]) == {}


def test_earlier_episodes_go_only_to_someone_who_watches_it_too(tv, shared, amy, bob, conn):
    _seen(conn, "amy", "501")
    _play(amy, shared, "503")
    assert _copy(amy, shared, "bob").status_code == 404
    assert get_progress(conn, "bob", ["501"]) == {}


def test_an_episode_the_other_is_part_way_through_keeps_its_place(tv, shared, amy, bob, conn):
    _seen(conn, "amy", "501", "502")
    _play(bob, shared, "502")
    tv.poll("playing", 300, 300)
    _command(bob, shared, "stop")
    _play(amy, shared, "503")
    _with(amy, shared, "bob")
    assert _copy(amy, shared, "bob").status_code == 200
    row = get_progress(conn, "bob", ["502"])["502"]
    assert (row.position_s, row.watched) == (300, True)


# ── what the remote is told ──


def test_whoever_started_it_from_their_phone_is_asked_for_a_while_and_nobody_else(
    tv, shared, amy, bob, clock
):
    _play(amy, shared)
    assert _tv_of(amy, shared)["play"]["asks"] is True
    assert _tv_of(bob, shared)["play"]["asks"] is False
    for _ in range(int(WITH_ASK_SECONDS // 10) + 1):
        clock.now += 10
        tv.poll("playing", 70, 70)
    assert _tv_of(amy, shared)["play"]["asks"] is False


def test_what_an_undo_puts_back_asks_nothing(tv, shared, amy, bob):
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    _play(bob, shared, "503")
    over = _tv_of(bob, shared)["play"]["play_id"]
    assert _play(amy, shared, "101", over=over).status_code == 200
    assert _tv_of(amy, shared)["play"]["asks"] is False


def test_the_episode_that_follows_by_itself_asks_nothing_and_is_watched_together_still(
    tv, shared, amy, bob, conn
):
    _play(amy, shared, "503")
    _with(amy, shared, "bob")
    tv.poll("playing", 2800, 2800)
    assert tv.ask("next").status_code == 200
    play = _tv_of(amy, shared)["play"]
    assert (play["rating_key"], play["asks"], play["together"]) == ("504", False, ["bob"])
    tv.poll("playing", 60, 60)
    _command(amy, shared, "stop")
    assert _place(conn, "bob", "504") == 60


def test_each_change_is_written_to_history_once(tv, shared, amy, bob, conn):
    _seen(conn, "amy", "501")
    _play(amy, shared, "503")
    _with(amy, shared, "bob")
    _with(amy, shared, "bob")
    _copy(amy, shared, "bob")
    _with(bob, shared, "bob", on=False)
    _with(bob, shared, "bob", on=False)
    assert _events(conn) == [
        ("sec:tv.together", "amy"),
        ("sec:tv.together_copied", "amy"),
        ("sec:tv.together_ended", "bob"),
    ]


# ── the repository ──


def test_the_titles_a_person_shares_name_only_those_they_share_a_tv_with(
    tv, shared, amy, bob, conn
):
    _play(amy, shared, "503")
    _with(amy, shared, "bob")
    ids = dict(conn.execute("SELECT username, id FROM admin_users").fetchall())
    assert together.shared_titles(conn, "amy") == {"9": [(ids["bob"], "bob")]}
    assert together.shared_titles(conn, "bob") == {"9": [(ids["amy"], "amy")]}
    assert bob.delete(f"/api/tvs/{shared}").status_code == 200
    assert together.shared_titles(conn, "amy") == {}
    assert together.shared_titles(conn, "bob") == {}


def test_those_who_watch_together_do_so_again_once_paired_with_one_tv_again(
    app, tv, shared, amy, bob, conn
):
    _play(amy, shared, "503")
    _with(amy, shared, "bob")
    _command(amy, shared, "stop")
    assert bob.delete(f"/api/tvs/{shared}").status_code == 200
    tv.pair(bob)
    _play(amy, shared, "503", position_s=0)
    assert _tv_of(amy, shared)["play"]["together"] == ["bob"]


def test_a_person_who_is_deleted_watches_with_nobody(tv, shared, amy, bob, conn):
    _play(amy, shared)
    _with(amy, shared, "bob")
    conn.execute("DELETE FROM admin_users WHERE username = 'bob'")
    conn.commit()
    assert conn.execute("SELECT count(*) FROM watch_together").fetchone()[0] == 0
