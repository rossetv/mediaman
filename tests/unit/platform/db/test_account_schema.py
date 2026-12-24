"""What the database keeps for a person: whose it is, and that it goes with them alone."""

from __future__ import annotations

import sqlite3

import pytest

from mediaman.platform.db import init_db

_PER_PERSON = {
    "user_avatars": "(user_id, kind, choice, updated_at) VALUES (?, 'drawn', 3, '2026')",
    "user_ratings": "(user_id, media_type, tmdb_id, level, updated_at)"
    " VALUES (?, 'movie', 7, 2, '2026')",
    "user_seen_titles": "(user_id, media_type, tmdb_id, through_season, seen_at)"
    " VALUES (?, 'tv', 7, 2, '2026')",
    "user_rating_asks": "(user_id, media_type, tmdb_id, asked_at) VALUES (?, 'movie', 7, '2026')",
    "user_searches": "(user_id, phrase_key, phrase, searched_at) VALUES (?, 'a', 'A', '2026')",
    "user_ai_phrases": "(user_id, phrases, made_at) VALUES (?, '[]', '2026')",
    "user_ai_answers": "(user_id, kind, query_key, answer, made_at)"
    " VALUES (?, 'ask', 'a', '[]', '2026')",
    "user_ai_runs": "(user_id, kind, started_at) VALUES (?, 'ask', '2026')",
}


@pytest.fixture
def conn(tmp_path):
    conn = init_db(str(tmp_path / "new.db"))
    for name in ("amy", "bob"):
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at) VALUES (?, 'h', '2020')",
            (name,),
        )
    conn.commit()
    yield conn
    conn.close()


def test_what_is_kept_for_a_person_goes_with_the_person_alone(conn):
    for table, values in _PER_PERSON.items():
        conn.executemany(f"INSERT INTO {table} {values}", [(1,), (2,)])
    conn.commit()

    conn.execute("DELETE FROM admin_users WHERE username = 'amy'")

    for table in _PER_PERSON:
        assert [r[0] for r in conn.execute(f"SELECT user_id FROM {table}")] == [2], table


def test_the_audit_log_keeps_the_rows_of_a_deleted_person(conn):
    conn.execute(
        "INSERT INTO audit_log (media_item_id, action, created_at, actor, actor_id)"
        " VALUES ('m', 'kept', '2026', 'amy', 1)"
    )

    conn.execute("DELETE FROM admin_users WHERE username = 'amy'")

    assert conn.execute("SELECT actor_id FROM audit_log").fetchone()[0] == 1


@pytest.mark.parametrize(
    ("table", "values"),
    [
        ("user_ratings", "VALUES (1, 'movie', 7, 0, NULL, NULL, '2026')"),
        ("user_ratings", "VALUES (1, 'movie', 7, 3, NULL, NULL, '2026')"),
        ("user_ratings", "VALUES (1, 'music', 7, 1, NULL, NULL, '2026')"),
        ("user_seen_titles", "VALUES (1, 'music', 7, NULL, NULL, 0, 0, NULL, NULL, '2026')"),
        ("user_seen_titles", "VALUES (1, 'movie', 7, 2, NULL, 0, 0, NULL, NULL, '2026')"),
        ("user_seen_titles", "VALUES (1, 'tv', 7, NULL, NULL, 0, 0, NULL, NULL, '2026')"),
        ("user_avatars", "VALUES (1, 'drawn', NULL, NULL, '2026')"),
        ("user_avatars", "VALUES (1, 'upload', NULL, NULL, '2026')"),
        ("user_avatars", "VALUES (1, 'upload', 2, 'a.png', '2026')"),
        ("user_searches", "VALUES (1, '', '', '2026')"),
    ],
)
def test_a_value_that_means_nothing_is_refused(conn, table, values):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute(f"INSERT INTO {table} {values}")


def test_a_person_has_one_rating_of_a_title(conn):
    insert = f"INSERT INTO user_ratings {_PER_PERSON['user_ratings']}"
    conn.executemany(insert, [(1,), (2,)])

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn.execute(insert, (1,))


def test_only_a_persons_newest_searches_and_answers_are_kept(conn):
    for table, bound in (("user_searches", 50), ("user_ai_answers", 100)):
        conn.execute(f"INSERT INTO {table} {_PER_PERSON[table]}", (2,))
        values = [(str(n), f"2026-{n:04}") for n in range(bound + 2)]
        # Newest first, so age decides what goes, not the order it was stored in.
        conn.executemany(
            f"INSERT INTO {table} "
            + (
                "VALUES (1, ?1, ?1, ?2)"
                if table == "user_searches"
                else "VALUES (1, 'ask', ?1, '[]', ?2)"
            ),
            values[::-1],
        )
        key = "phrase_key" if table == "user_searches" else "query_key"
        kept = {r[0] for r in conn.execute(f"SELECT {key} FROM {table} WHERE user_id = 1")}
        assert kept == {str(n) for n in range(2, bound + 2)}
        count = conn.execute(f"SELECT count(*) FROM {table} WHERE user_id = 2").fetchone()[0]
        assert count == 1


def test_a_dismissal_goes_with_its_user(tmp_path):
    conn = init_db(str(tmp_path / "new.db"))
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('amy','h','2020')"
    )
    conn.execute("INSERT INTO watch_dismissed VALUES ('amy', 'show:1', '2020')")
    conn.commit()

    conn.execute("DELETE FROM admin_users WHERE username='amy'")

    assert conn.execute("SELECT count(*) FROM watch_dismissed").fetchone()[0] == 0
    conn.close()


def test_a_persons_picks_and_plex_plays_go_with_the_person_alone(tmp_path):
    conn = init_db(str(tmp_path / "new.db"))
    for number, name in enumerate(("amy", "bob"), start=1):
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at) VALUES (?,'h','2020')",
            (name,),
        )
        conn.execute(
            "INSERT INTO user_picks (username, title, media_type, batch_id, created_at)"
            " VALUES (?, 'T', 'movie', '2026-01-01', '2026')",
            (name,),
        )
        conn.execute(
            "INSERT INTO user_pick_runs (username, requested_by, started_at)"
            " VALUES (?, 'scan', '2026')",
            (name,),
        )
        conn.execute(
            "INSERT INTO plex_links (username, plex_account_id, server_account_id, plex_name,"
            " server_id, linked_at) VALUES (?, ?, ?, 'P', 's', '2026')",
            (name, number, number),
        )
        conn.execute(
            "INSERT INTO plex_plays (username, history_key, media_type, title, viewed_at)"
            " VALUES (?, '/h/1', 'movie', 'T', '2026')",
            (name,),
        )
    conn.commit()

    conn.execute("DELETE FROM plex_links WHERE username='bob'")
    assert [r[0] for r in conn.execute("SELECT username FROM plex_plays")] == ["amy"]
    conn.execute("DELETE FROM admin_users WHERE username='amy'")
    for table in ("user_picks", "user_pick_runs"):
        assert [r[0] for r in conn.execute(f"SELECT username FROM {table}")] == ["bob"]
    assert conn.execute("SELECT count(*) FROM plex_plays").fetchone()[0] == 0
    conn.close()


def test_one_plex_account_belongs_to_one_person(tmp_path):
    conn = init_db(str(tmp_path / "new.db"))
    for name in ("amy", "bob"):
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at) VALUES (?,'h','2020')",
            (name,),
        )
    link = (
        "INSERT INTO plex_links (username, plex_account_id, server_account_id, plex_name,"
        " server_id, linked_at) VALUES (?, ?, ?, 'P', 's', '2026')"
    )
    conn.execute(link, ("amy", 7, 7))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(link, ("bob", 7, 8))
    conn.close()
