"""Tests for the tickets a TV reads its stream with."""

from __future__ import annotations

import sqlite3

import pytest

from mediaman.services.cast.tickets import TICKET_SECONDS, Recipe, TicketStore


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(clock) -> TicketStore:
    return TicketStore(clock=clock)


def _issue(store: TicketStore, stream: str = "s1", live=lambda t: True) -> str:
    return store.issue(stream, "alice", "session", live=live)


def test_a_ticket_reads_its_own_stream_only(store):
    first, second = _issue(store, "s1"), _issue(store, "s2")
    assert store.read(first).stream_id == "s1"
    assert store.read(second).stream_id == "s2"


def test_a_ticket_runs_out(store, clock):
    token = _issue(store)
    clock.now += TICKET_SECONDS - 1
    assert not store.expired(store.read(token))
    clock.now += 1
    assert store.expired(store.read(token))


@pytest.mark.parametrize("token", ["", "x" * 43, "short", "é" * 43, "a/b"])
def test_a_made_up_ticket_reads_nothing(store, token):
    _issue(store)
    assert store.read(token) is None


def test_the_store_never_holds_the_ticket_itself(store):
    token = _issue(store)
    assert token not in repr(vars(store))


def test_tickets_of_ended_streams_are_forgotten_at_the_next_issue(store):
    _issue(store, "ended")
    _issue(store, "new", live=lambda t: t.stream_id != "ended")
    assert "ended" not in repr(vars(store))


def test_a_ticket_that_ran_out_is_forgotten_at_the_next_issue_though_its_stream_lives(store, clock):
    token = _issue(store, "old")
    clock.now += TICKET_SECONDS
    _issue(store, "new")
    assert store.read(token) is None


def _kept_store(clock) -> tuple[TicketStore, sqlite3.Connection]:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return TicketStore(clock=clock, db=lambda: conn), conn


def test_a_stopped_stream_s_tickets_are_forgotten_and_no_other(clock):
    store, conn = _kept_store(clock)
    recipe = Recipe("101", "best", None, None)
    tokens = [
        store.issue(stream, user, "session", live=lambda t: True, recipe=recipe)
        for stream, user in (("s1", "alice"), ("s1", "bob"), ("s2", "alice"))
    ]

    store.drop_stream("s1", "alice")

    assert [store.read(t) is not None for t in tokens] == [False, True, True]
    assert conn.execute("SELECT COUNT(*) FROM cast_tickets").fetchone()[0] == 2


@pytest.mark.parametrize(
    "lookup",
    [
        "UPDATE cast_tickets SET session_ends = 1 WHERE session_hash = 'x'",
        "DELETE FROM cast_tickets WHERE expires_at <= 1",
    ],
)
def test_the_kept_tickets_are_looked_up_by_an_index(clock, lookup):
    store, conn = _kept_store(clock)
    _issue(store)
    plan = " ".join(row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + lookup))
    assert "USING INDEX" in plan


def test_the_table_is_set_up_once_per_connection(clock):
    store, conn = _kept_store(clock)
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    for _ in range(3):
        store.issue(
            "s1", "alice", "session", live=lambda t: True, recipe=Recipe("101", "best", None, None)
        )
    assert sum("CREATE TABLE" in s for s in statements) == 1


def test_a_table_an_older_mediaman_made_is_given_the_stream_and_stopped_by_it_after_a_restart(
    clock,
):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE cast_tickets (token_hash TEXT PRIMARY KEY, username TEXT NOT NULL,"
        " session_hash TEXT NOT NULL, session_ends REAL, expires_at REAL NOT NULL,"
        " rating_key TEXT NOT NULL, quality TEXT NOT NULL, audio TEXT, subtitle TEXT,"
        " boot TEXT NOT NULL)"
    )
    recipe = Recipe("101", "best", None, None)
    TicketStore(clock=clock, db=lambda: conn).issue(
        "s1", "alice", "session", live=lambda t: True, recipe=recipe
    )
    restarted = TicketStore(clock=clock, db=lambda: conn)
    restarted.drop_stream("s1", "bob")
    assert conn.execute("SELECT COUNT(*) FROM cast_tickets").fetchone()[0] == 1
    restarted.drop_stream("s1", "alice")
    assert conn.execute("SELECT COUNT(*) FROM cast_tickets").fetchone()[0] == 0
