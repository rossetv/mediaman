"""A person's own picks, as the mail carries them."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from mediaman.db import init_db

_NOW = datetime(2026, 5, 14, 12, 0, 0, tzinfo=UTC)


def test_an_own_pick_s_reason_never_gives_a_title_they_rated_down_as_why(db_path):
    from mediaman.services.mail.newsletter.summary import load_own_picks
    from tests.helpers.factories import insert_admin_user, insert_user_pick

    conn = init_db(str(db_path))
    insert_admin_user(conn, username="amy", role="viewer")
    with conn:
        conn.execute("UPDATE admin_users SET email = 'amy@example.com' WHERE username = 'amy'")
        conn.execute(
            "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, title, updated_at)"
            " SELECT id, 'movie', 7, -1, 'Sour', '2026' FROM admin_users WHERE username = 'amy'"
        )
    day = _NOW.strftime("%Y-%m-%d")
    kept = "You loved Alpha, and this is the same quiet dread."
    insert_user_pick(conn, "amy", title="P", tmdb_id=1, batch_id=day, reason=kept)
    insert_user_pick(
        conn, "amy", title="Q", tmdb_id=2, batch_id=day, reason="You loved Sour; this is as sharp."
    )

    picks = load_own_picks(conn, ["amy@example.com"], _NOW)["amy@example.com"]

    assert {p["title"]: p["reason"] for p in picks} == {"P": kept, "Q": None}


def _amy(conn):
    from tests.helpers.factories import insert_admin_user

    insert_admin_user(conn, username="amy", role="viewer")
    with conn:
        conn.execute("UPDATE admin_users SET email = 'amy@example.com' WHERE username = 'amy'")


def _batches(conn, days_ago_and_titles):
    from tests.helpers.factories import insert_user_pick

    n = 0
    for days_ago, titles in days_ago_and_titles:
        day = (_NOW - timedelta(days=days_ago)).strftime("%Y-%m-%d")
        for t in titles:
            n += 1
            insert_user_pick(conn, "amy", title=t, tmdb_id=n, batch_id=day, reason=f"why {t}")


def test_the_mail_draws_picks_not_yet_mailed_first_from_older_batches_too(db_path):
    from mediaman.services.mail.newsletter.summary import load_own_picks
    from tests.helpers.factories import insert_settings

    conn = init_db(str(db_path))
    _amy(conn)
    insert_settings(conn, ai_picks_per_person="6")
    _batches(conn, [(10, ["Old1", "Old2", "Old3", "Old4", "Old5"]), (0, ["New1", "New2"])])
    # Nothing has been mailed, so only the count (six) limits it, newest first.
    picks = load_own_picks(conn, ["amy@example.com"], _NOW)["amy@example.com"]
    assert [p["title"] for p in picks] == ["New1", "New2", "Old1", "Old2", "Old3", "Old4"]
    mailed = {"amy@example.com": [("movie", 6), ("movie", 7)]}
    picks = load_own_picks(conn, ["amy@example.com"], _NOW, mailed=mailed)["amy@example.com"]
    assert [p["title"] for p in picks] == ["Old1", "Old2", "Old3", "Old4", "Old5", "New1"]


def test_a_pick_older_than_the_window_is_never_drawn(db_path):
    from mediaman.services.mail.newsletter.summary import load_own_picks

    conn = init_db(str(db_path))
    _amy(conn)
    _batches(conn, [(40, ["Stale"]), (0, ["Fresh"])])
    mailed = {"amy@example.com": [("movie", 2)]}
    picks = load_own_picks(conn, ["amy@example.com"], _NOW, mailed=mailed)["amy@example.com"]
    assert [p["title"] for p in picks] == ["Fresh"]


def test_the_record_of_mailed_picks_round_trips_and_keeps_the_newest_first(db_path):
    from mediaman.services.mail.newsletter.sent import read_mailed_picks, write_mailed_picks

    conn = init_db(str(db_path))
    write_mailed_picks(conn, {"Amy@Example.com": [("movie", 1), ("tv", 2)]})
    write_mailed_picks(conn, {"amy@example.com": [("movie", 3), ("movie", 1)]})
    assert read_mailed_picks(conn) == {"amy@example.com": [("movie", 3), ("movie", 1), ("tv", 2)]}


def test_a_pick_shows_one_star_imdb_s_score_or_tmdb_s_when_imdb_has_none(db_path):
    from mediaman.services.mail.newsletter.summary import load_own_picks
    from tests.helpers.factories import insert_user_pick

    conn = init_db(str(db_path))
    _amy(conn)
    day = _NOW.strftime("%Y-%m-%d")
    with conn:
        insert_user_pick(
            conn, "amy", title="Both", tmdb_id=1, batch_id=day, rating=6.4, imdb_rating="6.6"
        )
        insert_user_pick(conn, "amy", title="Tmdb", tmdb_id=2, batch_id=day, rating=7.1)

    picks = load_own_picks(conn, ["amy@example.com"], _NOW)["amy@example.com"]

    assert {p["title"]: p["rating"] for p in picks} == {"Both": 6.6, "Tmdb": 7.1}


def test_the_intro_is_the_latest_done_run_s_and_missing_without_one(db_path):
    from mediaman.services.mail.newsletter.summary import load_own_intros

    conn = init_db(str(db_path))
    _amy(conn)
    if "intro" not in {r["name"] for r in conn.execute("PRAGMA table_info(user_pick_runs)")}:
        conn.execute("ALTER TABLE user_pick_runs ADD COLUMN intro TEXT")
    assert load_own_intros(conn, ["amy@example.com"]) == {}
    rows = [
        ("done", "2026-05-01T00:00:00Z", "Older line"),
        ("done", "2026-05-10T00:00:00Z", "  Newest line "),
        ("failed", "2026-05-12T00:00:00Z", "Never from a failed run"),
    ]
    with conn:
        for status, at, intro in rows:
            conn.execute(
                "INSERT INTO user_pick_runs (username, requested_by, status, started_at, intro)"
                " VALUES ('amy', 'amy', ?, ?, ?)",
                (status, at, intro),
            )
    assert load_own_intros(conn, ["amy@example.com"]) == {"amy@example.com": "Newest line"}


def test_the_intro_reads_as_none_when_the_column_does_not_exist(db_path):
    from mediaman.services.mail.newsletter.summary import load_own_intros

    conn = init_db(str(db_path))
    _amy(conn)
    if "intro" in {r["name"] for r in conn.execute("PRAGMA table_info(user_pick_runs)")}:
        conn.execute("ALTER TABLE user_pick_runs DROP COLUMN intro")
    assert load_own_intros(conn, ["amy@example.com"]) == {}


def test_the_intro_is_escaped_in_the_mail(db_path):
    from mediaman.services.mail.newsletter.render import _get_jinja_env

    env = _get_jinja_env()
    assert env is not None
    pick = {
        "id": None, "title": "T", "media_type": "movie", "category": "personal",
        "description": None, "reason": "<b>why</b>", "poster_url": "", "tmdb_id": 1,
        "rating": None, "rt_rating": None,
    }  # fmt: skip
    html = env.get_template("newsletter.html").render(
        report_date="1 May", preheader="", storage=None, new_items=[], more_new=0,
        coming_items=[], evicted_items=[], this_week_items=[pick], unlisted_picks=0,
        evicted_unlisted=0, dashboard_url="", base_url="", unsubscribe_url="",
        picks_intro="<script>x</script> Hi",
    )  # fmt: skip
    assert "<script>x</script>" not in html
    assert "&lt;script&gt;x&lt;/script&gt; Hi" in html
    assert "<b>why</b>" not in html


def test_the_mail_leaves_out_picks_rated_marked_watched_or_in_the_library(db_path):
    from mediaman.services.mail.newsletter.summary import load_own_picks
    from tests.helpers.factories import insert_media_item

    conn = init_db(str(db_path))
    _amy(conn)
    _batches(conn, [(0, ["Rated", "Marked", "Held", "Fresh"])])
    insert_media_item(conn, id="h", title="Held", plex_rating_key="h")
    with conn:
        conn.execute("UPDATE media_items SET tmdb_id = 3 WHERE id = 'h'")
        conn.execute(
            "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, title, updated_at)"
            " SELECT id, 'movie', 1, 2, 'Rated', '2026' FROM admin_users WHERE username = 'amy'"
        )
        conn.execute(
            "INSERT INTO user_seen_titles (user_id, media_type, tmdb_id, seen_at)"
            " SELECT id, 'movie', 2, '2026' FROM admin_users WHERE username = 'amy'"
        )
    picks = load_own_picks(conn, ["amy@example.com"], _NOW)["amy@example.com"]
    assert [p["title"] for p in picks] == ["Fresh"]


def test_the_mail_shows_as_many_picks_as_the_setting_from_the_whole_pool(db_path):
    from mediaman.services.mail.newsletter.summary import load_own_picks
    from tests.helpers.factories import insert_settings

    conn = init_db(str(db_path))
    _amy(conn)
    insert_settings(conn, ai_picks_per_person="6")
    # The newest batch holds only two: the rest come from the batches before it.
    _batches(conn, [(14, ["A", "B", "C"]), (7, ["D", "E", "F"]), (0, ["G", "H"])])
    picks = load_own_picks(conn, ["amy@example.com"], _NOW)["amy@example.com"]
    assert [p["title"] for p in picks] == ["G", "H", "D", "E", "F", "A"]


def test_the_mail_shows_no_more_than_twenty_picks_however_many_the_setting_keeps(db_path):
    from mediaman.services.mail.newsletter.summary import load_own_picks
    from tests.helpers.factories import insert_settings

    conn = init_db(str(db_path))
    _amy(conn)
    insert_settings(conn, ai_picks_per_person="40")
    _batches(conn, [(0, [f"T{i}" for i in range(30)])])
    picks = load_own_picks(conn, ["amy@example.com"], _NOW)["amy@example.com"]
    assert [p["title"] for p in picks] == [f"T{i}" for i in range(20)]
