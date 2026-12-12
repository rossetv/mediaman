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
    save_progress,
    unmark_watched,
)
from mediaman.web.routes import tv as tv_routes
from mediaman.web.routes.watch import stream_api
from tests.unit.web.test_tv import (  # noqa: F401
    Tv,
    _command,
    _play,
    _stream_of,
    _tv_of,
    amy,
    app,
    bob,
    clock,
    home,
    lookups,
    manager,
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


def test_a_place_only_a_phone_has_said_is_given_to_nobody(tv, shared, amy, bob, person, conn):
    cat = person("cat")
    tv.pair(cat)
    # Where its person asked for it to start, near its end: the TV has said nothing of it yet.
    _play(amy, shared, position_s=5500)
    assert _with(amy, shared, "bob").status_code == 200
    assert _place(conn, "bob") is None
    # Nor where a phone asked it to go, which it has not taken: where the TV last said it was.
    tv.poll("playing", 70, 70)
    assert _command(bob, shared, "seek", position_s=5900).status_code == 200
    assert _with(cat, shared, "cat").status_code == 200
    assert _place(conn, "cat") == 70
    assert get_progress(conn, "cat", ["101"])["101"].watched is False


def test_a_place_a_restart_took_from_a_phone_is_given_to_nobody(tv, shared, amy, bob, conn):
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    _with(amy, shared, "bob")
    # Sent where a phone asked, then started again there before the TV said a word of it.
    assert _command(bob, shared, "seek", position_s=5900).status_code == 200
    assert _command(amy, shared, "quality", quality="low").status_code == 200
    _command(amy, shared, "stop")
    assert _place(conn, "amy") == 5900
    assert _finished(conn, "bob") == (False, 70)


def test_one_who_watches_it_already_is_given_no_place_again(tv, shared, amy, bob, conn):
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    _with(amy, shared, "bob")
    tv.poll("playing", 400, 400)
    assert _with(amy, shared, "bob").status_code == 200
    # Theirs is what the play saves, as its person's is: not wherever it is at each tap.
    assert _place(conn, "bob") == 70


def test_one_who_joins_a_paused_play_has_its_place_over_their_own(
    tv, shared, amy, bob, conn, clock
):
    save_progress(
        conn,
        username="bob",
        rating_key="101",
        media_item_id="101",
        show_rating_key=None,
        position_s=100,
        duration_s=6000,
        played_s=100,
        now=now_utc(),
    )
    _play(amy, shared)
    clock.now += 11
    tv.poll("playing", 400, 400)
    tv.poll("paused", 400, 400)
    _with(bob, shared, "bob")
    assert _place(conn, "bob") == 400


def test_what_its_person_plays_on_their_phone_is_not_the_others(tv, shared, amy, bob, conn):
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    _with(amy, shared, "bob")
    _command(amy, shared, "stop")
    assert (_place(conn, "amy"), _place(conn, "bob")) == (70, 70)
    # On a page of their own, and on one that says it is a TV's.
    for page in ({}, {"page": "tv-000001"}):
        started = amy.post(
            "/api/watch/stream", json={"rating_key": "101", "quality": "best", **page}
        )
        assert started.status_code == 200, started.text
        stream = started.json()["stream_id"]
        said = {"stream_id": stream, "position_s": 3000, "played_s": 500}
        assert amy.post("/api/watch/progress", json=said).status_code == 200
        amy.post(f"/api/watch/stream/{stream}/stop", json={"position_s": 3100, "played_s": 600})
        assert (_place(conn, "amy"), _place(conn, "bob")) == (3100, 70)


def test_what_its_person_says_of_the_tvs_stream_from_a_phone_is_not_the_others(
    tv, shared, amy, bob, conn
):
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    _with(amy, shared, "bob")
    stream, _ = _stream_of(tv.token)
    amy.post(
        "/api/watch/progress", json={"stream_id": stream, "position_s": 5900, "played_s": 5000}
    )
    assert _place(conn, "bob") == 70


def test_a_place_guessed_for_a_tv_gone_quiet_is_its_persons_alone(
    tv, shared, amy, bob, conn, manager
):
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    _with(amy, shared, "bob")
    stream, _ = _stream_of(tv.token)
    stream_api.save_tv_place("amy", manager.peek(stream, "amy"), 900.0, 800.0, False)
    assert _place(conn, "bob") == 70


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


def _finished(conn, name, key="101"):
    row = get_progress(conn, name, [key])[key]
    return row.watched, row.position_s


def test_what_the_other_finished_stays_finished_when_its_person_plays_it_again(
    tv, shared, amy, bob, conn, clock
):
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    _with(amy, shared, "bob")
    clock.now += 11
    tv.poll("playing", 5900, 400)
    _command(amy, shared, "stop")
    assert _finished(conn, "bob") == (True, 5900)
    # Another night, perhaps alone at the TV: the two watch it together still, and nobody says
    # the other is there.
    _play(amy, shared)
    clock.now += 11
    tv.poll("playing", 300, 300)
    _command(amy, shared, "stop")
    assert _finished(conn, "amy") == (False, 300)
    assert _finished(conn, "bob") == (True, 5900)


def _bob_finished(conn):
    save_progress(
        conn,
        username="bob",
        rating_key="101",
        media_item_id="101",
        show_rating_key=None,
        position_s=5900,
        duration_s=6000,
        played_s=400,
        now=now_utc(),
    )


def test_what_one_said_to_watch_this_play_finished_stays_finished(
    tv, shared, amy, bob, conn, clock
):
    _bob_finished(conn)
    _play(amy, shared)
    _with(amy, shared, "bob")
    clock.now += 11
    tv.poll("playing", 300, 300)
    _command(amy, shared, "stop")
    assert _finished(conn, "amy") == (False, 300)
    assert _finished(conn, "bob") == (True, 5900)


def test_what_one_who_joins_finished_stays_finished_till_it_ends_again(
    tv, shared, amy, bob, conn, clock
):
    _bob_finished(conn)
    _play(amy, shared)
    clock.now += 11
    tv.poll("playing", 900, 300)
    assert _with(bob, shared, "bob").status_code == 200
    assert _finished(conn, "bob") == (True, 5900)
    # Played on to its end together, it is his watch still, from there.
    clock.now += 11
    tv.poll("playing", 5950, 600)
    _command(amy, shared, "stop")
    assert _finished(conn, "bob") == (True, 5950)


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


def test_once_its_person_has_left_the_tv_nobody_else_gets_anything_more(tv, shared, amy, bob, conn):
    _play(bob, shared)
    tv.poll("playing", 70, 70)
    _with(bob, shared, "amy")
    assert bob.delete(f"/api/tvs/{shared}").status_code == 200
    assert _place(conn, "amy") == 70
    assert together.partners_on_tv(conn, shared, "bob", "101") == []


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


def test_a_stop_with_nothing_played_since_leaves_the_mark_the_other_took_back(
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
    _command(amy, shared, "stop")
    assert get_progress(conn, "bob", ["101"])["101"].watched is False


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
    assert answer.json()["tv"]["play"]["joined"] is True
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


def test_one_who_joins_watches_with_the_plays_person_alone(tv, shared, amy, bob, person, conn):
    cat = person("cat")
    tv.pair(cat)
    _play(amy, shared)
    _with(amy, shared, "bob")
    _with(cat, shared, "cat")
    assert _tv_of(amy, shared)["play"]["together"] == ["bob", "cat"]
    assert _tv_of(bob, shared)["play"]["together"] == ["cat"]
    _command(amy, shared, "stop")
    # Cat joined Amy, not Bob, who may play it when she is not there.
    _play(bob, shared, position_s=0)
    assert _tv_of(bob, shared)["play"]["together"] == ["amy"]
    tv.poll("playing", 300, 300)
    _command(bob, shared, "stop")
    assert (_place(conn, "amy"), _place(conn, "bob"), _place(conn, "cat")) == (300, 300, None)


def test_one_who_leaves_it_leaves_the_plays_person(tv, shared, amy, bob, person, conn):
    cat = person("cat")
    tv.pair(cat)
    _play(amy, shared)
    _with(amy, shared, "bob")
    _with(amy, shared, "cat")
    assert _with(cat, shared, "cat", on=False).status_code == 200
    assert _tv_of(amy, shared)["play"]["together"] == ["bob"]
    tv.poll("playing", 300, 300)
    _command(amy, shared, "stop")
    assert (_place(conn, "amy"), _place(conn, "bob"), _place(conn, "cat")) == (300, 300, None)


def test_one_who_leaves_a_play_keeps_the_ties_made_on_another(tv, shared, amy, bob, person, conn):
    cat = person("cat")
    tv.pair(cat)
    _play(bob, shared)
    _with(cat, shared, "cat")
    _command(bob, shared, "stop")
    _play(amy, shared)
    _with(bob, shared, "bob")
    _with(cat, shared, "cat")
    assert _with(bob, shared, "bob", on=False).status_code == 200
    _command(amy, shared, "stop")
    _play(bob, shared, position_s=0)
    assert _tv_of(bob, shared)["play"]["together"] == ["cat"]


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


# ── from then on only ──


def test_nothing_either_saw_before_is_given_to_the_other_nor_can_be(tv, shared, amy, bob, conn):
    """What a person saw alone stays theirs: nobody puts history into another's account."""
    seen = [MarkTarget(key, "8", "9", 2880) for key in ("501", "502")]
    mark_watched(conn, "amy", seen, now_utc())
    _play(amy, shared, "503")
    tv.poll("playing", 600, 600)
    answer = _with(amy, shared, "bob")
    assert sorted(answer.json()) == ["ok", "tv"]
    assert sorted(get_progress(conn, "bob", ["501", "502", "503"])) == ["503"]
    body = {"play_id": _tv_of(amy, shared)["play"]["play_id"], "person": "bob"}
    assert amy.post(f"/api/tvs/{shared}/together/copy", json=body).status_code in (404, 405)
    assert sorted(get_progress(conn, "bob", ["501", "502", "503"])) == ["503"]


# ── whose play it is, as one ──


def test_the_tv_is_told_everyone_who_watches_what_plays_on_it(tv, shared, amy, bob, person):
    tv.pair(person("cat"))
    _play(amy, shared)
    play = tv.poll()["play"]
    assert (play["by"], play["together"]) == ("amy", [])
    # Whom it is asked of is for its person's remote, not the TV.
    assert "asks" not in play
    _with(amy, shared, "bob")
    assert tv.poll()["play"]["together"] == ["bob"]
    _with(amy, shared, "cat")
    assert tv.poll()["play"]["together"] == ["bob", "cat"]
    _with(amy, shared, "bob", on=False)
    assert tv.poll()["play"]["together"] == ["cat"]


def test_one_who_does_not_watch_it_is_told_all_who_do_and_one_who_does_the_others(
    tv, shared, amy, bob, person
):
    cat = person("cat")
    tv.pair(cat)
    _play(amy, shared)
    _with(amy, shared, "bob")
    theirs = _tv_of(cat, shared)["play"]
    assert (theirs["by"], theirs["together"], theirs["joined"]) == ("amy", ["bob"], False)
    his = _tv_of(bob, shared)["play"]
    assert (his["by"], his["together"], his["joined"]) == ("amy", [], True)


def test_playing_over_what_several_watch_names_them_all_but_the_one_who_asks(
    tv, shared, amy, bob, person
):
    cat = person("cat")
    tv.pair(cat)
    _play(amy, shared)
    tv.poll("playing", 70, 70)
    _with(amy, shared, "bob")
    asked = _play(cat, shared, "102").json()
    assert (asked["error"], asked["by"], asked["together"]) == ("in_use", "amy", ["bob"])
    # One of them who plays something else is told of the rest alone.
    asked = _play(bob, shared, "102").json()
    assert (asked["error"], asked["by"], asked["together"]) == ("in_use", "amy", [])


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
    _play(amy, shared, "503")
    _with(amy, shared, "bob")
    _with(amy, shared, "bob")
    _with(bob, shared, "bob", on=False)
    _with(bob, shared, "bob", on=False)
    assert _events(conn) == [
        ("sec:tv.together", "amy"),
        ("sec:tv.together_ended", "bob"),
    ]
    # Whose play it was is kept with it: the one who changed it need not be them.
    told = conn.execute("SELECT detail FROM audit_log WHERE action = 'sec:tv.together_ended'")
    assert '"with":"amy"' in told.fetchone()[0]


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


def _ties(conn):
    return conn.execute("SELECT count(*) FROM watch_together").fetchone()[0]


def test_one_who_leaves_the_tv_watches_with_nobody_there_and_not_again_once_back(
    tv, shared, amy, bob, conn
):
    _play(amy, shared, "503")
    _with(amy, shared, "bob")
    _command(amy, shared, "stop")
    assert bob.delete(f"/api/tvs/{shared}").status_code == 200
    assert _ties(conn) == 0
    tv.pair(bob)
    _play(amy, shared, "503", position_s=0)
    assert _tv_of(amy, shared)["play"]["together"] == []


def test_one_who_leaves_a_tv_still_watches_with_whoever_shares_another_with_them(
    app, tv, shared, amy, bob, person, conn
):
    cat = person("cat")
    tv.pair(cat)
    _play(amy, shared)
    _with(amy, shared, "bob")
    _with(amy, shared, "cat")
    other = Tv(app)
    other.pair(amy, name="Bedroom")
    other.pair(bob)
    assert amy.delete(f"/api/tvs/{shared}").status_code == 200
    ids = dict(conn.execute("SELECT username, id FROM admin_users").fetchall())
    rows = conn.execute("SELECT user_id, with_id FROM watch_together").fetchall()
    assert [tuple(row) for row in rows] == [(ids["amy"], ids["bob"])]


def test_a_tv_unpaired_for_everyone_ends_the_ties_of_those_who_share_no_other(
    app, tv, shared, amy, bob, person, conn
):
    cat = person("cat")
    tv.pair(cat)
    _play(amy, shared)
    _with(amy, shared, "bob")
    _with(amy, shared, "cat")
    other = Tv(app)
    other.pair(amy, name="Bedroom")
    other.pair(cat)
    assert tv.post("unpair").status_code == 200
    rows = conn.execute("SELECT with_id FROM watch_together").fetchall()
    assert [row[0] for row in rows] == [
        conn.execute("SELECT id FROM admin_users WHERE username = 'cat'").fetchone()[0]
    ]


def test_one_an_admin_unpairs_watches_with_nobody_there(tv, shared, amy, bob, person, conn):
    _play(amy, shared)
    _with(amy, shared, "bob")
    root = person("root", role="admin")
    assert root.delete(f"/api/tvs/{shared}/people/bob").status_code == 200
    assert _ties(conn) == 0


def test_one_whose_password_changes_watches_with_nobody(tv, shared, amy, bob, conn):
    _play(amy, shared)
    _with(amy, shared, "bob")
    conn.execute("UPDATE admin_users SET must_change_password = 1 WHERE username = 'bob'")
    conn.commit()
    assert _ties(conn) == 0


def test_a_person_who_is_deleted_watches_with_nobody(tv, shared, amy, bob, conn):
    _play(amy, shared)
    _with(amy, shared, "bob")
    conn.execute("DELETE FROM admin_users WHERE username = 'bob'")
    conn.commit()
    assert conn.execute("SELECT count(*) FROM watch_together").fetchone()[0] == 0
