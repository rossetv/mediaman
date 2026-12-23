"""The requests an earlier version noted are asks from the first start on."""

from __future__ import annotations

from contextlib import closing

from mediaman.platform.db import init_db


def test_a_request_noted_before_becomes_an_ask_once_and_an_unsure_one_none(db_path):
    with closing(init_db(str(db_path))) as conn, conn:
        conn.execute(
            "INSERT INTO admin_users (id, username, password_hash, created_at)"
            " VALUES (1, 'ana', 'x', '2026-01-01')"
        )
        conn.executemany(
            "INSERT INTO user_download_requests"
            " (user_id, media_type, tmdb_id, requested_at, asked_seasons) VALUES (1, ?, ?, ?, ?)",
            [
                ("movie", 7, "2026-05-01", None),
                ("tv", 9, "2026-05-02", "[2]"),
                # It does not say which seasons.
                ("tv", 8, "2026-05-03", None),
            ],
        )
    with closing(init_db(str(db_path))) as conn, conn:
        # The older version runs again, and the film is taken back in it.
        conn.execute("INSERT INTO cancelled_requests VALUES (1, 'movie', 7, '2026-05-09')")
    init_db(str(db_path)).close()

    with closing(init_db(str(db_path))) as conn:
        asks = conn.execute(
            "SELECT media_type, tmdb_id, seasons, asked_at, ended_at FROM asks"
        ).fetchall()
    assert [tuple(row) for row in asks] == [
        ("movie", 7, "[-1]", "2026-05-01", "2026-05-09"),
        ("tv", 9, "[2]", "2026-05-02", None),
    ]
