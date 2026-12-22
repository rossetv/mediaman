"""init_db adds the later columns to a database made before them."""

from __future__ import annotations

import sqlite3

import pytest

from mediaman.domain.downloads._notification_claims import _claim_pending_notifications
from mediaman.domain.library.scanner.repository import (
    carry_film_keeps,
    carry_last_watched,
    save_pruned_keeps,
    take_pruned_keeps,
)
from mediaman.platform.db import init_db
from mediaman.web.repository.delete_intents import reconcile_pending_delete_intents

_OLD_MEDIA_ITEMS = """
CREATE TABLE media_items (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    media_type TEXT NOT NULL,
    show_title TEXT,
    season_number INTEGER,
    plex_library_id INTEGER NOT NULL,
    plex_rating_key TEXT NOT NULL,
    sonarr_id INTEGER,
    radarr_id INTEGER,
    show_rating_key TEXT,
    added_at TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    poster_path TEXT,
    last_watched_at TEXT,
    last_scanned_at TEXT
);
"""


def _columns(conn: sqlite3.Connection) -> set[str]:
    return {r[1] for r in conn.execute("PRAGMA table_info(media_items)")}


def test_old_database_gains_columns_and_keeps_rows(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(_OLD_MEDIA_ITEMS)
    old.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " added_at, file_path, file_size_bytes) VALUES ('1','T','movie',1,'k','2020','/m/T',5)"
    )
    old.commit()
    old.close()

    init_db(path).close()
    conn = init_db(path)

    assert {"tmdb_id", "tvdb_id", "tracked_files", "year"} <= _columns(conn)
    row = conn.execute("SELECT * FROM media_items").fetchall()
    assert len(row) == 1
    assert (row[0]["title"], row[0]["file_size_bytes"]) == ("T", 5)
    assert row[0]["tmdb_id"] is None and row[0]["tracked_files"] is None
    assert conn.execute("SELECT count(*) FROM deleted_media").fetchone()[0] == 0
    conn.close()


def test_fresh_database_has_columns(tmp_path):
    conn = init_db(str(tmp_path / "new.db"))
    assert {"tmdb_id", "tvdb_id", "tracked_files", "year"} <= _columns(conn)
    conn.close()


_OLD_DOWNLOAD_NOTIFICATIONS = """
CREATE TABLE download_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    title TEXT NOT NULL,
    media_type TEXT NOT NULL,
    tmdb_id INTEGER,
    service TEXT NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    tvdb_id INTEGER,
    claimed_at TEXT
);
INSERT INTO download_notifications (email, title, media_type, service, created_at, tvdb_id)
VALUES ('a@example.com', 'Show', 'tv', 'sonarr', strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'), 9);
"""


def test_a_pending_notification_of_an_old_database_can_still_be_claimed(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(_OLD_DOWNLOAD_NOTIFICATIONS)
    old.close()

    init_db(path).close()
    conn = init_db(path)

    row = conn.execute("SELECT username FROM download_notifications").fetchone()
    assert row["username"] is None
    claimed = _claim_pending_notifications(conn)
    assert [(r.tvdb_id, r.season_number) for r in claimed] == [(9, None)]
    conn.close()


_OLD_DELETE_INTENTS = """
CREATE TABLE delete_intents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_item_id TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    last_error TEXT
);
INSERT INTO delete_intents (media_item_id, target_kind, target_id, started_at)
VALUES ('m1', 'radarr', '1', '2020');
"""


def test_an_open_delete_intent_of_an_old_database_can_still_be_closed(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(_OLD_DELETE_INTENTS)
    old.close()

    init_db(path).close()
    conn = init_db(path)

    assert reconcile_pending_delete_intents(conn) == 1
    conn.close()


_OLD_WATCH_TABLES = """
CREATE TABLE watch_progress (
    username TEXT NOT NULL,
    rating_key TEXT NOT NULL,
    media_item_id TEXT,
    show_rating_key TEXT,
    position_s REAL NOT NULL DEFAULT 0,
    duration_s REAL NOT NULL DEFAULT 0,
    watched INTEGER NOT NULL DEFAULT 0,
    credited_at TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (username, rating_key)
);
INSERT INTO watch_progress (username, rating_key, position_s, updated_at)
VALUES ('amy', '7', 12.5, '2020');
CREATE TABLE suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    media_type TEXT NOT NULL,
    created_at TEXT NOT NULL
);
INSERT INTO suggestions (title, media_type, created_at) VALUES ('T', 'movie', '2020');
"""


def test_an_old_database_gains_the_mark_columns_and_keeps_its_rows(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(_OLD_WATCH_TABLES)
    old.close()

    init_db(path).close()
    conn = init_db(path)

    progress = conn.execute("SELECT position_s, seen_at FROM watch_progress").fetchone()
    assert tuple(progress) == (12.5, None)
    assert conn.execute("SELECT backdrop_url FROM suggestions").fetchone()[0] is None
    assert {"episode_count", "episode_keys"} <= _columns(conn)
    conn.close()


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


def test_plays_made_before_they_were_kept_apart_are_taken_over(tmp_path):
    path = str(tmp_path / "old.db")
    conn = init_db(path)
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('amy','h','2020')"
    )
    for item, kind, title, show in (
        ("m", "movie", "Film", None),
        ("s", "tv_season", "Show S1", "Show"),
        ("u", "movie", "Unplayed", None),
    ):
        conn.execute(
            "INSERT INTO media_items (id, title, media_type, show_title, plex_library_id,"
            " plex_rating_key, added_at, file_path, file_size_bytes, tmdb_id)"
            " VALUES (?, ?, ?, ?, 1, ?, '2020', '/m', 1, 5)",
            (item, title, kind, show, item),
        )
    conn.executemany(
        "INSERT INTO watch_progress (username, rating_key, media_item_id, show_rating_key,"
        " credited_at, updated_at) VALUES ('amy', ?, ?, ?, ?, '2024')",
        [
            ("m", "m", None, "2023"),
            ("e1", "s", "k", "2021"),
            ("e2", "s", "k", "2022"),
            ("u", "u", None, None),
        ],
    )
    conn.execute("DROP TABLE played_titles")
    conn.commit()
    conn.close()

    init_db(path).close()
    conn = init_db(path)

    rows = conn.execute("SELECT * FROM played_titles ORDER BY title").fetchall()
    assert [tuple(r) for r in rows] == [
        ("amy", "movie", "Film", 5, "2023"),
        ("amy", "tv", "Show", 5, "2022"),
    ]
    conn.close()


_OLD_PRUNED_KEEPS = """
CREATE TABLE pruned_keeps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_item_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    season_number INTEGER,
    action TEXT NOT NULL,
    scheduled_at TEXT NOT NULL,
    execute_at TEXT,
    token_used INTEGER NOT NULL,
    snoozed_at TEXT,
    snooze_duration TEXT
);
"""
_OLD_INSERT = (
    "INSERT INTO pruned_keeps (media_item_id, file_path, season_number, action, scheduled_at, "
    "execute_at, token_used, snoozed_at, snooze_duration) "
    "VALUES (?, ?, NULL, 'protected_forever', '2026', NULL, 0, NULL, NULL)"
)


def test_keeps_an_older_version_set_aside_before_or_after_are_given_back_by_path(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(_OLD_MEDIA_ITEMS + _OLD_PRUNED_KEEPS)
    old.execute(_OLD_INSERT, ("1", "/m/a.mkv"))
    old.commit()
    old.close()

    init_db(path).close()
    conn = init_db(path)
    conn.execute(_OLD_INSERT, ("2", "/m/b.mkv"))

    rows = conn.execute("SELECT tmdb_id, plex_library_id FROM pruned_keeps").fetchall()
    assert [tuple(row) for row in rows] == [(None, None), (None, None)]
    for file in ("/m/a.mkv", "/m/b.mkv"):
        assert len(take_pruned_keeps(conn, "new", file, None)) == 1
    conn.close()


def test_a_film_kept_in_an_old_database_is_set_aside_with_its_match(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(_OLD_MEDIA_ITEMS + _OLD_PRUNED_KEEPS)
    old.close()
    conn = init_db(path)
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " added_at, file_path, file_size_bytes, tmdb_id)"
        " VALUES ('1','T','movie',3,'1','2020','/m/T',5,7)"
    )
    conn.execute(
        "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, token_used)"
        " VALUES ('1', 'protected_forever', '2026', 0)"
    )

    save_pruned_keeps(conn, ["1"])

    rows = conn.execute("SELECT tmdb_id, plex_library_id FROM pruned_keeps").fetchall()
    assert [tuple(row) for row in rows] == [(7, 3)]
    conn.close()


_OLD_PRUNED = """
CREATE TABLE pruned_show_seasons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    show_rating_key TEXT NOT NULL,
    media_item_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    season_number INTEGER
);
CREATE TABLE pruned_watches (
    media_item_id TEXT PRIMARY KEY,
    file_path TEXT NOT NULL,
    season_number INTEGER,
    show_title TEXT,
    tmdb_id INTEGER,
    tvdb_id INTEGER,
    last_watched_at TEXT NOT NULL
);
INSERT INTO pruned_watches VALUES ('gone', '/m/a', 1, 'T', 7, 8, '2026');
"""


def test_a_watch_an_older_version_set_aside_is_found_by_its_ids(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(_OLD_MEDIA_ITEMS + _OLD_PRUNED_KEEPS + _OLD_PRUNED)
    old.close()
    init_db(path).close()
    conn = init_db(path)
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, season_number, plex_library_id,"
        " plex_rating_key, added_at, file_path, file_size_bytes, tvdb_id)"
        " VALUES ('new','T','tv_season',1,3,'new','2020','/m/b',5,8)"
    )

    carry_last_watched(conn, "new")

    row = conn.execute("SELECT last_watched_at FROM media_items").fetchone()
    assert row["last_watched_at"] == "2026"
    conn.close()


def test_a_kept_season_an_older_version_set_aside_is_given_back_by_its_match(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(
        _OLD_MEDIA_ITEMS
        + _OLD_PRUNED
        + _OLD_PRUNED_KEEPS.replace(
            "snooze_duration TEXT", "snooze_duration TEXT, tmdb_id INTEGER, plex_library_id INTEGER"
        )
    )
    old.execute(
        "INSERT INTO pruned_keeps (media_item_id, file_path, season_number, action, scheduled_at,"
        " token_used, tmdb_id, plex_library_id)"
        " VALUES ('gone', '/m/a', 1, 'protected_forever', '2026', 0, 7, 3)"
    )
    old.commit()
    old.close()
    conn = init_db(path)
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, season_number, plex_library_id,"
        " plex_rating_key, added_at, file_path, file_size_bytes, tmdb_id, tvdb_id)"
        " VALUES ('new','T','tv_season',1,3,'new','2020','/m/b',5,7,8)"
    )

    carry_film_keeps(conn)

    kept = conn.execute("SELECT media_item_id FROM scheduled_actions").fetchall()
    assert [row["media_item_id"] for row in kept] == ["new"]
    conn.close()


_FILM = (
    "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
    " added_at, file_path, file_size_bytes, last_scanned_at)"
    " VALUES (?, 'T', 'movie', 1, ?, '2020', ?, 5, ?)"
)


def test_an_item_an_older_version_stored_is_first_listed_when_it_was_last_seen(tmp_path):
    """Before or after the column came: an older version may run again and store more."""
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(_OLD_MEDIA_ITEMS)
    old.execute(_FILM, ("before", "before", "/m/a.mkv", "2026-01-01"))
    old.commit()
    old.close()
    conn = init_db(path)
    conn.execute(_FILM, ("after", "after", "/m/b.mkv", "2026-02-02"))
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " added_at, file_path, file_size_bytes, last_scanned_at, first_listed_at)"
        " VALUES ('own', 'T', 'movie', 1, 'own', '2020', '/m/c.mkv', 5, '2026-03-03', '2025')"
    )
    conn.commit()
    conn.close()

    conn = init_db(path)

    rows = conn.execute("SELECT id, first_listed_at FROM media_items ORDER BY id").fetchall()
    assert [tuple(row) for row in rows] == [
        ("after", "2026-02-02"),
        ("before", "2026-01-01"),
        ("own", "2025"),
    ]
    conn.close()


_OLD_ADMIN_SESSIONS = """
CREATE TABLE admin_sessions (
    token TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    token_hash TEXT,
    last_used_at TEXT,
    fingerprint TEXT,
    issued_ip TEXT,
    device_label TEXT,
    public_id TEXT
);
"""


def test_old_sessions_gain_remembered_unset_and_still_sign_in(tmp_path):
    from datetime import timedelta

    from mediaman.domain.auth._token_hashing import hash_token
    from mediaman.domain.auth.session_store import validate_session
    from mediaman.shared.time import now_utc

    path = str(tmp_path / "old.db")
    token = "ab" * 32
    now = now_utc()
    old = sqlite3.connect(path)
    old.executescript(_OLD_ADMIN_SESSIONS)
    old.execute(
        "INSERT INTO admin_sessions (token, token_hash, username, created_at, expires_at,"
        " last_used_at, fingerprint) VALUES (?, ?, 'admin', ?, ?, ?, '')",
        (
            hash_token(token),
            hash_token(token),
            now.isoformat(),
            (now + timedelta(days=1)).isoformat(),
            now.isoformat(),
        ),
    )
    old.commit()
    old.close()

    conn = init_db(path)
    assert [r["remembered"] for r in conn.execute("SELECT remembered FROM admin_sessions")] == [0]
    assert validate_session(conn, token) == "admin"
    conn.close()


def test_an_old_database_dates_a_mark_only_row_by_when_it_was_seen_and_leaves_played_rows(
    tmp_path,
):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(
        _OLD_WATCH_TABLES.split("CREATE TABLE suggestions")[0]
        .replace("updated_at TEXT NOT NULL,", "updated_at TEXT NOT NULL, seen_at TEXT,")
        .replace(
            "VALUES ('amy', '7', 12.5, '2020');",
            "VALUES ('amy', '7', 12.5, '2020');"
            "INSERT INTO watch_progress (username, rating_key, updated_at, seen_at)"
            " VALUES ('amy', 'mark', '1970-01-01T00:00:00+00:00', '2025-01-01'),"
            " ('amy', 'played', '2026-01-01', '2025-06-01');",
        )
    )
    old.close()

    def held(conn):
        return [
            tuple(r)
            for r in conn.execute(
                "SELECT rating_key, marked_at FROM watch_progress ORDER BY rating_key"
            )
        ]

    first = init_db(path)
    expected = [("7", None), ("mark", "2025-01-01"), ("played", None)]
    assert held(first) == expected
    first.close()

    again = init_db(path)
    assert held(again) == expected
    again.close()


_OLD_ADMIN_USERS = """
CREATE TABLE admin_users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    email TEXT
);
INSERT INTO admin_users (username, password_hash, created_at, email)
VALUES ('amy', 'h', '2020', 'amy@example.com');
"""


def test_old_users_and_sessions_gain_the_email_choices_unset_and_on(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(_OLD_ADMIN_USERS + _OLD_ADMIN_SESSIONS)
    old.execute(
        "INSERT INTO admin_sessions (token, username, created_at, expires_at)"
        " VALUES ('t', 'amy', '2020', '2099')"
    )
    old.commit()
    old.close()

    conn = init_db(path)

    user = conn.execute(
        "SELECT email, notify_weekly, notify_ready, notify_updates FROM admin_users"
    ).fetchone()
    assert tuple(user) == ("amy@example.com", None, 1, 1)
    session = conn.execute("SELECT email_prompt_done FROM admin_sessions").fetchone()
    assert session["email_prompt_done"] == 0
    conn.close()


def test_an_older_database_gains_the_fit_of_each_pick_and_keeps_its_picks(tmp_path):
    path = str(tmp_path / "old.db")
    conn = init_db(path)
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('amy','h','2020')"
    )
    conn.execute(
        "INSERT INTO user_picks (username, title, media_type, batch_id, created_at)"
        " VALUES ('amy', 'T', 'movie', '2026-01-01', '2026')"
    )
    for column in ("fit_score", "fit_parts", "fit_at"):
        conn.execute(f"ALTER TABLE user_picks DROP COLUMN {column}")
    conn.commit()
    conn.close()

    conn = init_db(path)

    row = conn.execute("SELECT title, fit_score, fit_parts, fit_at FROM user_picks").fetchone()
    assert tuple(row) == ("T", None, None, None)
    conn.close()


def test_an_older_database_gains_the_indexers_expiry_date_and_keeps_its_indexers(tmp_path):
    path = str(tmp_path / "old.db")
    conn = init_db(path)
    conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('Example', 'https://idx.example', 'x', '2026')"
    )
    for column in ("expires_on", "expiry_notice"):
        conn.execute(f"ALTER TABLE engine_indexers DROP COLUMN {column}")
    conn.commit()
    conn.close()

    conn = init_db(path)

    row = conn.execute("SELECT name, expires_on, expiry_notice FROM engine_indexers").fetchone()
    assert tuple(row) == ("Example", None, None)
    conn.close()


def test_only_a_press_of_an_older_database_reads_as_asked_for(tmp_path):
    path = str(tmp_path / "old.db")
    conn = init_db(path)
    conn.execute("ALTER TABLE engine_grabs DROP COLUMN asked")
    # A press was the only download at priority 100.
    conn.executemany(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, priority,"
        " state_since, created_at, updated_at)"
        " VALUES (?, 'movie', 1, 'Example', 'upgrade', ?, '2026', '2026', '2026')",
        [("pressed", 100), ("swept", -50)],
    )
    conn.commit()
    conn.close()

    conn = init_db(path)

    rows = conn.execute("SELECT asked FROM engine_grabs ORDER BY id").fetchall()
    assert [r[0] for r in rows] == [1, 0]
    conn.close()


def test_an_older_database_gains_the_mark_of_rules_made_for_titles_and_keeps_its_rules(tmp_path):
    path = str(tmp_path / "old.db")
    conn = init_db(path)
    conn.execute("ALTER TABLE engine_quality_profiles DROP COLUMN for_titles")
    conn.commit()
    conn.close()

    conn = init_db(path)
    # An older version names its columns when it stores rules.
    conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES ('Small', 'tv', 'SDTV', 'SDTV', 'SDTV')"
    )

    marks = conn.execute("SELECT for_titles FROM engine_quality_profiles").fetchall()
    assert [m[0] for m in marks] == [0, 0, 0]
    conn.close()


def test_rules_of_an_older_database_are_not_taken_for_ones_the_page_made(tmp_path):
    path = str(tmp_path / "old.db")
    conn = init_db(path)
    conn.execute("ALTER TABLE engine_quality_profiles DROP COLUMN page_made")
    conn.commit()
    conn.close()

    conn = init_db(path)

    marks = conn.execute("SELECT page_made FROM engine_quality_profiles").fetchall()
    assert [m[0] for m in marks] == [0, 0]
    conn.close()


def test_episodes_stored_before_the_night_they_aired_was_kept_have_none(tmp_path):
    path = str(tmp_path / "old.db")
    conn = init_db(path)
    conn.execute("INSERT INTO engine_series (tmdb_id, title, added_at) VALUES (1, 'Show', 'then')")
    conn.execute(
        "INSERT INTO engine_episodes (series_id, season_number, episode_number, air_date_utc)"
        " VALUES (1, 1, 1, '2026-12-02T04:35:00+00:00')"
    )
    conn.execute("ALTER TABLE engine_episodes DROP COLUMN aired_on")
    conn.commit()
    conn.close()

    conn = init_db(path)
    rows = conn.execute("SELECT air_date_utc, aired_on FROM engine_episodes").fetchall()
    assert [tuple(row) for row in rows] == [("2026-12-02T04:35:00+00:00", None)]
    conn.close()
