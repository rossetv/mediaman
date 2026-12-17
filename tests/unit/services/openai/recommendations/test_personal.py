"""Each person's own picks: made from their plays alone, stored as theirs alone."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
import requests

from mediaman.db import init_db
from mediaman.scanner.repository.media_items import delete_media_items
from mediaman.services.downloads import requested
from mediaman.services.last_active import mark_active
from mediaman.services.media_meta.tmdb import TmdbClient
from mediaman.services.openai.recommendations import (
    candidates,
    fit_review,
    mix,
    personal,
    prompts,
    user_picks,
)
from mediaman.services.openai.recommendations.persist import store_batch
from mediaman.services.openai.recommendations.pick_outcomes import record_open
from mediaman.services.openai.recommendations.plays import PlayedTitle, person_plays
from mediaman.services.openai.recommendations.styles import Anchor, set_choice
from mediaman.services.openai.recommendations.taste import Rating
from mediaman.services.openai.recommendations.taste_portrait import save_note
from mediaman.services.openai.recommendations.user_picks import RefreshState
from mediaman.services.watch_catalog import TitleNotFound, TmdbUnavailable
from mediaman.web.repository.watch_progress import save_progress
from tests.helpers.factories import (
    insert_media_item,
    insert_settings,
    insert_suggestion,
    insert_user_pick,
)

_KEY = "0123456789abcdef" * 4
NOW = datetime(2026, 5, 20, 12, 0, tzinfo=UTC)
NEW_YORK = ZoneInfo("America/New_York")
_PORTRAIT = {
    "summary": "Quiet dramas.",
    "lanes": [{"name": "Quiet dramas", "share": 100, "anchors": ["A"], "loves": "Long takes."}],
    "avoid": [],
    "stretch": {"appetite": "some", "note": ""},
}


def _person(conn, username):
    # A stand-in hash: a real one takes a third of a second.
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at, role)"
        " VALUES (?, 'x', ?, 'viewer')",
        (username, _ago(days=100)),
    )
    conn.commit()


def _ago(**delta) -> str:
    return (NOW - timedelta(**delta)).isoformat()


@pytest.fixture
def conn(db_path, freezer):
    freezer.move_to(NOW)
    conn = init_db(str(db_path))
    for name in ("amy", "bob"):
        _person(conn, name)
    insert_settings(conn, openai_api_key="sk-test")
    yield conn
    conn.close()


@pytest.fixture
def openai(monkeypatch):
    """Answers every call with ``items`` (or raises ``error``); ``prompts`` are what was sent."""
    fake = MagicMock(prompts=[], items=[], error=None, left=[], fit_prompts=[], fit_items=[])

    def call(
        job, instructions, prompt, conn, *, secret_key=None, schema=None, web_search=False, **_
    ):
        fake.prompts.append(f"{instructions}\n{prompt}")
        fake.left.append(_["time_left"]() if _.get("time_left") else None)
        if fake.error:
            raise fake.error
        # A pick is kept only with a reason naming a title that led to it: one is given to
        # each answer that has none of its own.
        newest = re.search(r"^H1: (.+) \((?:movie|tv)\)", prompt, re.MULTILINE)
        if newest is None:
            return fake.items
        tie = {"because_of": ["H1"], "reason": f"You watched {newest[1]}; this has its pull."}
        return [item if "because_of" in item else {**item, **tie} for item in fake.items]

    monkeypatch.setattr(prompts, "ask", call)
    monkeypatch.setattr(mix, "ask", call)

    def score(job, instructions, prompt, conn, **_):
        fake.fit_prompts.append(prompt)
        return fake.fit_items

    monkeypatch.setattr(fit_review, "ask", score)
    monkeypatch.setattr("mediaman.services.media_meta.tmdb.TmdbClient.from_db", lambda *_a: None)
    monkeypatch.setattr("mediaman.services.media_meta.omdb.fetch_ratings", lambda *_a, **_k: {})
    return fake


def _pick(title: str, media_type: str = "movie", **extra) -> dict:
    return {"title": title, "media_type": media_type, "reason": f"A story of {title}.", **extra}


def _play(conn, username, title, when=None, *, show=None, movie_key=None, **row):
    """*username* plays a movie *title*, or an episode of the show *title* with key *show*."""
    key = movie_key or f"k{conn.execute('SELECT COUNT(*) FROM watch_progress').fetchone()[0]}"
    item = f"i-{show or title}"
    if not conn.execute("SELECT 1 FROM media_items WHERE id = ?", (item,)).fetchone():
        insert_media_item(
            conn,
            id=item,
            title=title,
            media_type="tv_season" if show else "movie",
            show_title=title if show else None,
            show_rating_key=show,
            plex_rating_key=item,
        )
    values = {
        "username": username,
        "rating_key": key,
        "media_item_id": item,
        "show_rating_key": show,
        "watched": 1,
        "updated_at": when or _ago(days=1),
        **row,
    }
    conn.execute(
        f"INSERT INTO watch_progress ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
        tuple(values.values()),
    )
    conn.commit()
    # Playing here is use of mediaman.
    mark_active(conn, username, datetime.fromisoformat(values["updated_at"]))


def _plays(conn, username, *titles, **kwargs):
    for title in titles:
        _play(conn, username, title, **kwargs)


def _link(conn, username, account=7):
    conn.execute(
        "INSERT INTO plex_links (username, plex_account_id, server_account_id, plex_name,"
        " server_id, linked_at) VALUES (?, ?, ?, 'P', 's', ?)",
        (username, account, account, _ago(days=60)),
    )
    conn.commit()


def _plex_play(conn, username, title, when, *, show_title=None):
    conn.execute(
        "INSERT INTO plex_plays (username, history_key, media_type, title, show_title, viewed_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            username,
            f"/h/{title}/{when}",
            "episode" if show_title else "movie",
            title,
            show_title,
            when,
        ),
    )
    conn.commit()


def _make(conn, username, plex=None) -> int:
    run = user_picks.start_run(conn, username, "scan", NOW)
    return personal.make_picks(conn, username, plex, run, secret_key=_KEY)


def _titles(conn, username) -> list[str]:
    return [r["title"] for r in user_picks.fetch_picks(conn, username)]


class TestPlays:
    def test_only_the_persons_own_plays_newest_first_a_show_once(self, conn):
        _play(conn, "amy", "Old Film", _ago(days=9))
        _play(conn, "amy", "Show", _ago(days=8), show="s1")
        _play(conn, "amy", "Show", _ago(days=2), show="s1")
        _play(conn, "bob", "Bobs Film", _ago(days=1))

        assert [(p.kind, p.title) for p in person_plays(conn, "amy")] == [
            ("tv", "Show"),
            ("movie", "Old Film"),
        ]

    def test_a_mark_or_a_glance_is_not_a_play_and_a_credited_one_is(self, conn):
        _play(conn, "amy", "Marked", "1970-01-01T00:00:00+00:00", seen_at=_ago(days=1))
        _play(conn, "amy", "Glanced", watched=0)
        _play(conn, "amy", "Credited", watched=0, credited_at=_ago(days=1))
        _play(conn, "amy", "Begun again", watched=0, seen_at=_ago(days=5))

        assert {p.title for p in person_plays(conn, "amy")} == {"Credited", "Begun again"}

    def test_plex_plays_count_for_their_owner_and_merge_with_those_here(self, conn):
        _link(conn, "amy")
        _play(conn, "amy", "Film", _ago(days=5))
        _plex_play(conn, "amy", "Film", _ago(days=1))
        _plex_play(conn, "amy", "Pilot", _ago(days=2), show_title="Plex Show")

        assert [(p.kind, p.title, p.in_plex) for p in person_plays(conn, "amy")] == [
            ("movie", "Film", True),
            ("tv", "Plex Show", True),
        ]
        assert person_plays(conn, "bob") == []

    def _watch(self, conn, username, item, *, show=None, played_s=600.0, key=None):
        save_progress(
            conn,
            username=username,
            rating_key=key or item,
            media_item_id=item,
            show_rating_key=show,
            position_s=600,
            duration_s=3600,
            played_s=played_s,
            now=NOW,
        )

    def test_a_credited_play_outlives_its_title_and_goes_with_the_person(self, conn):
        insert_media_item(conn, id="f", title="Film", plex_rating_key="f")
        conn.execute("UPDATE media_items SET tmdb_id = 7")
        insert_media_item(conn, id="g", title="Glanced at", plex_rating_key="g")
        season = {"media_type": "tv_season", "show_rating_key": "s", "plex_rating_key": "s1"}
        insert_media_item(conn, id="s1", title="Show S1", show_title="Show", **season)
        self._watch(conn, "amy", "f")
        self._watch(conn, "amy", "g", played_s=20.0)
        self._watch(conn, "amy", "s1", show="s", key="e1")
        self._watch(conn, "amy", "not-scanned-yet", show="s", key="e2")
        before = person_plays(conn, "amy")

        delete_media_items(conn, ["f", "g", "s1"])
        conn.execute("DELETE FROM watch_progress")
        conn.commit()

        assert {(p.kind, p.title, p.tmdb_id) for p in before} == {
            ("movie", "Film", 7),
            ("tv", "Show", None),
        }
        assert set(person_plays(conn, "amy")) == set(before)
        assert person_plays(conn, "bob") == []
        conn.execute("DELETE FROM admin_users WHERE username = 'amy'")
        _person(conn, "amy")
        assert person_plays(conn, "amy") == []

    def test_a_title_renamed_since_it_was_played_counts_once(self, conn):
        insert_media_item(conn, id="f", title="Old Name", plex_rating_key="f")
        conn.execute("UPDATE media_items SET tmdb_id = 7")
        self._watch(conn, "amy", "f")
        conn.execute("UPDATE media_items SET title = 'New Name'")
        assert len(person_plays(conn, "amy")) == 1


class TestMaking:
    def test_neither_persons_titles_nor_any_name_reach_the_others_prompt(self, conn, openai):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        _plays(conn, "bob", "Rho", "Sigma", "Tau", "Phi", "Psi")
        insert_user_pick(conn, "bob", title="Bobs Earlier Pick", batch_id="2026-05-10")
        insert_suggestion(conn, title="Household Pick", category="personal", batch_id="2026-05-10")

        _make(conn, "amy")
        _make(conn, "bob")

        amys, bobs = openai.prompts
        assert "Alpha" in amys and "Rho" in bobs
        assert "Bobs Earlier Pick" in bobs
        for title in ("Rho", "Sigma", "Tau", "Phi", "Psi", "Bobs Earlier Pick", "Household Pick"):
            assert title not in amys
        for title in ("Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Household Pick"):
            assert title not in bobs
        for prompt in openai.prompts:
            assert "amy" not in prompt and "bob" not in prompt

    def test_picks_are_stored_as_the_persons_own_and_never_among_the_shared(self, conn, openai):
        _plays(conn, "amy", "Beta", "Gamma", "Delta", "Epsilon")
        _play(conn, "amy", "Alpha", _ago(hours=1))
        openai.items = [
            _pick("New One", because_of=["H1"], reason="You watched Alpha; this has its pull.")
        ]

        assert _make(conn, "amy") == 1

        assert _titles(conn, "amy") == ["New One"]
        assert _titles(conn, "bob") == []
        assert conn.execute("SELECT COUNT(*) FROM suggestions").fetchone()[0] == 0
        [row] = user_picks.fetch_picks(conn, "amy")
        pick = user_picks.fetch_pick(conn, "amy", row["id"])
        assert pick.because_of == ("Alpha",)
        assert user_picks.fetch_pick(conn, "bob", row["id"]) is None

    def test_a_failed_second_pass_still_stores_the_first(self, conn, openai, monkeypatch):
        _plays(conn, "amy", "Beta", "Gamma", "Delta", "Epsilon")
        _play(conn, "amy", "Alpha", _ago(hours=1))
        tie = {"because_of": ["H1"], "reason": "You watched Alpha; this has its pull."}
        answers = iter([[_pick(f"New {n}", **tie) for n in range(20)], []])
        monkeypatch.setattr(prompts, "ask", lambda *_a, **_k: next(answers))
        monkeypatch.setattr(mix, "ask", lambda *_a, **_k: next(answers))
        assert _make(conn, "amy") == 14
        assert next(answers, "both calls made") == "both calls made"
        assert conn.execute("SELECT status FROM user_pick_runs").fetchone()[0] == "done"

    def test_each_pick_is_stored_with_its_fit_scored_after_the_person_was_told(self, conn, openai):
        _plays(conn, "amy", "Beta", "Gamma", "Delta", "Epsilon")
        _play(conn, "amy", "Alpha", _ago(hours=1))
        openai.items = [_pick("New One")]
        openai.fit_items = [
            {
                "id": "P1",
                "parts": [
                    {"criterion": c, "score": 2, "why": "H1"}
                    for c in ("lane", "form", "makers", "near", "wants")
                ],
            }
        ]

        assert _make(conn, "amy") == 1

        [prompt] = openai.fit_prompts
        assert "H1: Alpha" in prompt and '"title": "New One"' in prompt
        row = conn.execute("SELECT fit_score, fit_parts FROM user_picks").fetchone()
        assert row["fit_score"] == 10 and "Alpha" in row["fit_parts"]

    def test_a_scoring_that_fails_stores_the_picks_unscored(self, conn, openai, monkeypatch):
        _plays(conn, "amy", "Beta", "Gamma", "Delta", "Epsilon")
        _play(conn, "amy", "Alpha", _ago(hours=1))
        openai.items = [_pick("New One")]

        def broken(*_a, **_k):
            raise ValueError("an answer no one foresaw")

        monkeypatch.setattr(fit_review, "ask", broken)

        assert _make(conn, "amy") == 1
        row = conn.execute("SELECT title, fit_score, fit_at FROM user_picks").fetchone()
        assert tuple(row) == ("New One", None, None)

    def test_under_five_titles_nothing_is_sent(self, conn, openai):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta")
        openai.items = [_pick("New One")]

        assert _make(conn, "amy") == 0
        assert openai.prompts == []

    def test_what_the_person_knows_or_the_library_holds_is_left_out(self, conn, openai):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        _link(conn, "amy")
        _plex_play(conn, "amy", "Gone Film", _ago(days=2))
        insert_media_item(conn, id="held", title="Held (1999)", plex_rating_key="held")
        conn.execute(
            "INSERT INTO deleted_media (audit_id, media_type, title)"
            " VALUES (1, 'tv_season', 'Deleted Show')"
        )
        insert_user_pick(conn, "amy", title="Picked Before", batch_id="2026-05-01")
        insert_user_pick(conn, "amy", title="Picked Long Ago", batch_id="2026-03-01")
        insert_suggestion(conn, title="Shared Now", batch_id="2026-05-19")
        insert_suggestion(conn, title="Shared Before", batch_id="2026-05-12")
        openai.items = [
            _pick("Alpha"),
            _pick("Gone Film"),
            _pick("Held"),
            _pick("Deleted Show: Season 2", "tv"),
            _pick("Picked Before"),
            _pick("Shared Now"),
            _pick("Fresh"),
            _pick("Fresh"),
            _pick("Shared Before"),
            _pick("Picked Long Ago"),
        ]

        _make(conn, "amy")

        today = [r["title"] for r in user_picks.fetch_picks(conn, "amy", latest_only=True)]
        # Picked Long Ago is among the person's newest picks still, so it is not picked again.
        # A title once among the shared picks keeps none of these out.
        assert today == ["Shared Now", "Fresh", "Shared Before"]

    def test_fourteen_are_kept(self, conn, openai):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        openai.items = [_pick(f"New {n}") for n in range(20)]
        assert _make(conn, "amy") == 14

    def test_a_second_run_today_adds_its_picks_and_repeats_none(self, conn, openai):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        today = NOW.strftime("%Y-%m-%d")
        insert_user_pick(conn, "amy", title="Had", batch_id=today, downloaded_at=_ago(hours=1))
        insert_user_pick(conn, "amy", title="Unwanted", batch_id=today)
        insert_user_pick(conn, "bob", title="Bobs", batch_id=today)
        openai.items = [_pick("Had"), _pick("New")]

        _make(conn, "amy")

        marks = {r["title"]: r["downloaded_at"] for r in user_picks.fetch_picks(conn, "amy")}
        assert marks == {"Had": _ago(hours=1), "Unwanted": None, "New": None}
        assert _titles(conn, "bob") == ["Bobs"]

    def test_a_run_that_gives_nothing_keeps_the_earlier_batch_and_is_marked_failed(
        self, conn, openai
    ):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        insert_user_pick(conn, "amy", title="Earlier", batch_id="2026-05-01")

        assert _make(conn, "amy") == 0

        assert _titles(conn, "amy") == ["Earlier"]
        assert conn.execute("SELECT status FROM user_pick_runs").fetchone()[0] == "failed"

    @pytest.mark.parametrize(("found", "suggested"), [([], 0), (["Film 1", "Film 2"], 2)])
    def test_a_run_that_gives_nothing_logs_its_counts_and_names_nothing(
        self, conn, openai, caplog, found, suggested
    ):
        _plays(conn, "amy", *(f"Film {n}" for n in range(5)))
        openai.items = [_pick(title) for title in found]

        with caplog.at_level(logging.WARNING, logger="mediaman"):
            assert _make(conn, "amy") == 0

        [said] = [r for r in caplog.records if r.name == personal.__name__]
        assert said.args == (5, suggested)
        assert "Film" not in said.getMessage() and "amy" not in said.getMessage()

    def test_only_the_servers_owner_has_the_servers_stars_sent(self, conn, openai):
        plex = MagicMock()
        plex.get_user_ratings.return_value = [{"title": "Starred", "type": "movie", "stars": 5.0}]
        for name, account in (("amy", 1), ("bob", 8)):
            _plays(conn, name, f"{name[0]}1x", f"{name[0]}2x", f"{name[0]}3x", "Four", "Five")
            _link(conn, name, account)

        _make(conn, "amy", plex)
        _make(conn, "bob", plex)

        assert ["Starred" in p for p in openai.prompts] == [True, False]

    def test_stars_plex_will_not_give_do_not_cost_the_picks(self, conn, openai):
        plex = MagicMock()
        plex.get_user_ratings.side_effect = requests.ConnectionError("down")
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        _link(conn, "amy", 1)
        openai.items = [_pick("New")]
        assert _make(conn, "amy", plex) == 1

    def test_picks_made_from_plex_plays_are_marked_so_and_dropped_if_unlinked_meanwhile(
        self, conn, openai, monkeypatch
    ):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta")
        _link(conn, "amy")
        _plex_play(conn, "amy", "Epsilon", _ago(days=1))
        openai.items = [_pick("New")]

        assert _make(conn, "amy") == 1
        assert conn.execute("SELECT uses_plex FROM user_picks").fetchone()[0] == 1

        conn.execute("DELETE FROM user_picks")
        conn.commit()
        real = personal.enrich_recommendations

        def unlink_then_enrich(*args, **kwargs):
            conn.execute("DELETE FROM plex_links")
            conn.commit()
            return real(*args, **kwargs)

        monkeypatch.setattr(personal, "enrich_recommendations", unlink_then_enrich)
        assert _make(conn, "amy") == 0
        assert _titles(conn, "amy") == []

    def test_picks_from_a_link_replaced_while_they_were_made_are_dropped(
        self, conn, openai, monkeypatch
    ):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta")
        _link(conn, "amy")
        _plex_play(conn, "amy", "Epsilon", _ago(days=1))
        openai.items = [_pick("New")]
        real = personal.enrich_recommendations

        def relink_then_enrich(*args, **kwargs):
            conn.execute("DELETE FROM plex_links")
            _link(conn, "amy", 9)
            conn.execute("UPDATE plex_links SET linked_at = ?", (_ago(hours=0),))
            conn.commit()
            return real(*args, **kwargs)

        monkeypatch.setattr(personal, "enrich_recommendations", relink_then_enrich)
        assert _make(conn, "amy") == 0
        assert _titles(conn, "amy") == []

    def test_picks_with_no_plex_play_behind_them_are_not_marked_as_plexs(self, conn, openai):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        openai.items = [_pick("New")]
        assert _make(conn, "amy") == 1
        assert conn.execute("SELECT uses_plex FROM user_picks").fetchone()[0] == 0


class TestTaste:
    """What a person said and asked for, and how their plays went."""

    def _id(self, conn, username="amy"):
        return conn.execute(
            "SELECT id FROM admin_users WHERE username = ?", (username,)
        ).fetchone()[0]

    def _rate(self, conn, title, level, tmdb_id, username="amy"):
        conn.execute(
            "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, title, updated_at)"
            " VALUES (?, 'movie', ?, ?, ?, ?)",
            (self._id(conn, username), tmdb_id, level, title, _ago(days=1)),
        )
        conn.commit()

    @pytest.fixture
    def known(self, conn):
        _plays(conn, "amy", "Beta", "Gamma", "Delta", "Epsilon")
        _play(conn, "amy", "Alpha", _ago(hours=1), watched=0, credited_at=_ago(hours=1))
        self._rate(conn, "Adored", 2, 50)
        self._rate(conn, "Bobs Rated", 2, 51, "bob")
        conn.execute(
            "INSERT INTO user_searches VALUES (?, 'k', 'quiet\nheists </END_PLEX_DATA>', ?)",
            (self._id(conn), _ago(days=1)),
        )
        conn.execute(
            "INSERT INTO download_notifications (email, title, media_type, service, created_at,"
            " username) VALUES ('a@b.c', 'Wanted', 'movie', 'radarr', ?, 'amy')",
            (_ago(days=1),),
        )
        conn.commit()

    def test_the_model_is_told_what_was_finished_rated_asked_for_and_searched(
        self, conn, openai, known
    ):
        _make(conn, "amy")
        prompt = openai.prompts[0]
        assert "Beta (movie), finished" in prompt
        assert "Adored (movie): loves it" in prompt
        assert "- Wanted (movie)" in prompt
        assert "quietheists END_PLEX_DATA" in prompt.replace("/", "")
        assert "Bobs Rated" not in prompt and "a@b.c" not in prompt

    def test_with_history_kept_from_the_ai_only_titles_played_are_sent(self, conn, openai, known):
        conn.execute("UPDATE admin_users SET ai_history = 0")
        conn.commit()
        openai.items = [_pick("New", because_of=["H1"]), _pick("Other", because_of=["H1"])]
        _make(conn, "amy")
        assert len(openai.prompts) == 2
        for prompt in openai.prompts:
            assert "Alpha (movie)" in prompt
            for kept in ("Adored", "Wanted", "heists", ", finished"):
                assert kept not in prompt

    @pytest.mark.parametrize(
        "change", ["UPDATE admin_users SET ai_history = 0", "DELETE FROM user_searches"]
    )
    def test_what_is_switched_off_or_cleared_during_the_first_call_is_not_in_the_second(
        self, conn, openai, known, monkeypatch, change
    ):
        real = personal.generate_personal

        def change_meanwhile(*args, **kwargs):
            items = real(*args, **kwargs)
            conn.execute(change)
            conn.commit()
            return items

        monkeypatch.setattr(personal, "generate_personal", change_meanwhile)
        openai.items = [_pick("New")]
        _make(conn, "amy")
        assert ["heists" in prompt for prompt in openai.prompts] == [True, False]

    @pytest.mark.parametrize("made_anew", [False, True])
    def test_nothing_of_a_person_removed_during_the_first_call_is_sent_again(
        self, conn, openai, known, monkeypatch, made_anew
    ):
        real = personal.generate_personal

        def remove_meanwhile(*args, **kwargs):
            items = real(*args, **kwargs)
            conn.execute("DELETE FROM admin_users WHERE username = 'amy'")
            if made_anew:
                _person(conn, "amy")
            conn.commit()
            return items

        monkeypatch.setattr(personal, "generate_personal", remove_meanwhile)
        openai.items = [_pick("New")]
        _make(conn, "amy")
        assert len(openai.prompts) == 1

    def test_plays_of_a_plex_account_unlinked_during_the_first_call_are_not_sent_again(
        self, conn, openai, known, monkeypatch
    ):
        _link(conn, "amy")
        _plex_play(conn, "amy", "Plex Film", _ago(days=1))
        real = personal.generate_personal

        def unlink_meanwhile(*args, **kwargs):
            items = real(*args, **kwargs)
            conn.execute("DELETE FROM plex_links")
            conn.commit()
            return items

        monkeypatch.setattr(personal, "generate_personal", unlink_meanwhile)
        openai.items = [_pick("New")]
        _make(conn, "amy")
        assert ["Plex Film" in prompt for prompt in openai.prompts] == [True]

    @pytest.mark.parametrize("ai_history", [0, 1])
    def test_a_strong_no_is_never_picked_and_a_not_for_me_comes_last(
        self, conn, openai, monkeypatch, ai_history
    ):
        conn.execute("UPDATE admin_users SET ai_history = ?", (ai_history,))
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        self._rate(conn, "Hated", -2, 61)
        self._rate(conn, "Meh", -1, 62)
        self._rate(conn, "Known", 1, 63)
        ids = {"Hated": 61, "Meh": 62, "Known": 63}
        client = MagicMock()
        client.search_results_or_raise.side_effect = lambda title, **_k: [
            {"id": ids.get(title, 99), "title": title}
        ]
        client.details.return_value = None
        client.shape_card = TmdbClient.shape_card
        monkeypatch.setattr(TmdbClient, "from_db", lambda *_a: client)
        monkeypatch.setattr(candidates, "tmdb_similar", lambda *_a, **_k: [])
        openai.items = [_pick(t) for t in ("Meh", "Hated", "Known", "Fine")]
        _make(conn, "amy")
        assert _titles(conn, "amy") == ["Fine", "Meh"]

    @pytest.mark.parametrize("ai_history", [0, 1])
    def test_a_title_marked_watched_is_not_picked_and_only_its_marker_is_told_it_was_not_played(
        self, conn, openai, ai_history
    ):
        conn.execute("UPDATE admin_users SET ai_history = ?", (ai_history,))
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        for name, title, tmdb_id in (("amy", "Marked", 71), ("bob", "Bobs Marked", 72)):
            conn.execute(
                "INSERT INTO user_seen_titles (user_id, media_type, tmdb_id, title, seen_at)"
                " VALUES (?, 'movie', ?, ?, '2026')",
                (self._id(conn, name), tmdb_id, title),
            )
        conn.commit()
        openai.items = [_pick("Marked"), _pick("Bobs Marked"), _pick("Fine")]

        _make(conn, "amy")

        assert set(_titles(conn, "amy")) == {"Bobs Marked", "Fine"}
        sent = openai.prompts[0]
        assert "Marked as watched, not played:\n- Marked (movie)" in sent
        assert "Bobs Marked" not in sent
        history = sent.split("History:\n", 1)[1].split("\n\n", 1)[0]
        assert "Alpha (movie)" in history

    def test_a_film_marked_in_the_library_is_told_as_marked_and_a_played_one_stays_history(
        self, conn, openai
    ):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        _play(conn, "amy", "Shelf", "1970-01-01T00:00:00+00:00", seen_at=_ago(days=1))
        _play(conn, "bob", "Bobs Shelf", "1970-01-01T00:00:00+00:00", seen_at=_ago(days=1))
        # Marked as a title too, after playing it: it stays a play.
        conn.execute("UPDATE media_items SET tmdb_id = 81 WHERE title = 'Alpha'")
        conn.execute(
            "INSERT INTO user_seen_titles (user_id, media_type, tmdb_id, title, seen_at)"
            " VALUES (?, 'movie', 81, 'Alpha', '2026')",
            (self._id(conn),),
        )
        conn.commit()

        _make(conn, "amy")

        sent = openai.prompts[0]
        marked = sent.split("Marked as watched, not played:\n", 1)[1].split("\n\n", 1)[0]
        assert marked.split("\n<", 1)[0].splitlines() == ["- Shelf (movie)"]
        assert "Bobs Shelf" not in sent
        history = sent.split("History:\n", 1)[1].split("\n\n", 1)[0]
        assert "Alpha (movie)" in history

    def test_a_title_rated_while_the_model_thinks_is_left_out(self, conn, openai, monkeypatch):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        real = personal.generate_personal

        def rate_meanwhile(*args, **kwargs):
            items = real(*args, **kwargs)
            self._rate(conn, "Hated", -2, 61)
            return items

        monkeypatch.setattr(personal, "generate_personal", rate_meanwhile)
        openai.items = [_pick("Hated"), _pick("Fine")]
        _make(conn, "amy")
        assert _titles(conn, "amy") == ["Fine"]

    def test_a_pick_only_a_title_rated_down_led_to_is_not_kept(self, conn, openai):
        _plays(conn, "amy", "Beta", "Gamma", "Delta", "Epsilon")
        _play(conn, "amy", "Alpha", _ago(hours=1))
        conn.execute("UPDATE media_items SET tmdb_id = 5 WHERE title = 'Alpha'")
        self._rate(conn, "Another Name", -1, 5)
        openai.items = [_pick("New", because_of=["H1"])]
        assert _make(conn, "amy") == 0
        assert user_picks.fetch_picks(conn, "amy") == []

    @pytest.mark.parametrize(
        ("row", "days", "note"),
        [
            ({}, 1, "finished"),
            ({"seen_at": _ago(days=30)}, 1, "watched again"),
            (
                {"watched": 0, "credited_at": "x", "position_s": 30, "duration_s": 90},
                60,
                "left part way",
            ),
            ({"watched": 0, "credited_at": "x", "position_s": 30, "duration_s": 90}, 3, ""),
            ({"show": "s"}, 60, "left after 1 episode"),
            ({"show": "s"}, 3, "1 episode"),
        ],
    )
    def test_how_a_play_went(self, conn, row, days, note):
        _play(conn, "amy", "Film", _ago(days=days), **row)
        assert [p.note for p in person_plays(conn, "amy")] == [note]

    def test_a_film_played_in_plex_twice_weeks_apart_was_watched_again(self, conn):
        _link(conn, "amy")
        for days in (40, 3):
            _plex_play(conn, "amy", "Film", _ago(days=days))
        assert [p.note for p in person_plays(conn, "amy")] == ["watched again"]


class TestRunsItBelongsTo:
    def test_a_person_made_anew_meanwhile_gets_none_of_the_old_ones_picks(
        self, conn, openai, monkeypatch
    ):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        openai.items = [_pick("New")]
        real = personal.enrich_recommendations

        def replace_then_enrich(*args, **kwargs):
            conn.execute("DELETE FROM admin_users WHERE username = 'amy'")
            _person(conn, "amy")
            assert isinstance(user_picks.start_run(conn, "amy", "person", NOW), int)
            return real(*args, **kwargs)

        monkeypatch.setattr(personal, "enrich_recommendations", replace_then_enrich)

        assert _make(conn, "amy") == 0
        assert _titles(conn, "amy") == []
        assert conn.execute("SELECT finished_at FROM user_pick_runs").fetchone()[0] is None

    def test_a_run_already_ended_stores_nothing(self, conn, openai):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        openai.items = [_pick("New")]
        run = user_picks.start_run(conn, "amy", "scan", NOW)
        user_picks.finish_run(conn, run, "failed", NOW)
        assert personal.make_picks(conn, "amy", None, run, secret_key=_KEY) == 0

    def test_looking_up_gets_only_what_the_model_left_of_a_persons_time(
        self, conn, openai, monkeypatch
    ):
        _plays(conn, "amy", "Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        openai.items = [_pick("New")]
        given = []
        monkeypatch.setattr(
            personal, "enrich_recommendations", lambda *_a, **k: given.append(k["seconds"])
        )
        for took in (10.0, 360.0):
            # The run and the person's time start at 0; the model has answered by any later reading.
            times = iter([0.0, 0.0])
            run = user_picks.start_run(conn, "amy", "scan", NOW)
            personal.make_picks(
                conn, "amy", None, run, secret_key=_KEY, clock=lambda t=times, e=took: next(t, e)
            )
        assert given == [60.0, 30.0]


class TestEligible:
    def _done(self, conn, username, when, status="done"):
        conn.execute(
            "INSERT INTO user_pick_runs (username, requested_by, status, started_at, finished_at)"
            " VALUES (?, 'scan', ?, ?, ?)",
            (username, status, when, when),
        )
        conn.commit()

    def test_five_titles_make_a_person_eligible(self, conn):
        _plays(conn, "amy", "A", "B", "C", "D", "E")
        _plays(conn, "bob", "A", "B", "C", "D")
        assert personal.eligible_people(conn, NOW) == ["amy"]

    def test_nothing_done_since_the_last_batch_waits_until_it_is_a_week_old(self, conn):
        _plays(conn, "amy", "A", "B", "C", "D", "E", when=_ago(days=29))
        _plays(conn, "bob", "A", "B", "C", "D", "E", when=_ago(days=29))
        self._done(conn, "amy", _ago(days=6))
        self._done(conn, "bob", _ago(days=7))
        for name in ("amy", "bob"):
            insert_user_pick(conn, name, batch_id="2026-05-13")
            mark_active(conn, name, NOW - timedelta(days=1))
        assert personal.eligible_people(conn, NOW) == ["bob"]

    def test_week_old_picks_are_made_again_only_for_someone_who_used_mediaman_since(self, conn):
        _plays(conn, "amy", "A", "B", "C", "D", "E", when=_ago(days=10))
        _plays(conn, "bob", "A", "B", "C", "D", "E", when=_ago(days=10))
        for name in ("amy", "bob"):
            self._done(conn, name, _ago(days=8))
            insert_user_pick(conn, name, batch_id="2026-05-12")
        mark_active(conn, "bob", NOW - timedelta(days=1))
        assert personal.eligible_people(conn, NOW) == ["bob"]

    def _at(self, local: str) -> str:
        """*local*, a time in New York, as runs are dated."""
        return datetime.fromisoformat(local).replace(tzinfo=NEW_YORK).astimezone(UTC).isoformat()

    @pytest.mark.parametrize(
        ("every", "done_at", "due"),
        [
            # Made by the 09:00 scan yesterday: due at 04:30 the next morning, not two days on.
            (1, "2026-05-19T09:00", True),
            # Yesterday in New York, though the same day in UTC.
            (1, "2026-05-19T23:00", True),
            (1, "2026-05-20T00:30", False),
            (3, "2026-05-18T09:00", False),
            (3, "2026-05-17T23:59", True),
        ],
    )
    def test_a_change_is_due_once_the_last_batch_is_as_many_days_old_as_the_admin_set(
        self, conn, monkeypatch, every, done_at, due
    ):
        insert_settings(conn, scan_timezone="America/New_York")
        monkeypatch.setattr(
            personal.ai_options, "picks_every_days", lambda _c: every, raising=False
        )
        now = datetime.fromisoformat(self._at("2026-05-20T04:30"))
        _plays(conn, "amy", "A", "B", "C", "D", "E", when=(now - timedelta(minutes=5)).isoformat())
        insert_user_pick(conn, "amy", batch_id="2026-05-17")
        self._done(conn, "amy", self._at(done_at))
        assert personal.eligible_people(conn, now) == (["amy"] if due else [])

    def test_a_rating_a_dismissal_a_mark_or_a_new_portrait_is_a_change(self, conn):
        _plays(conn, "amy", "A", "B", "C", "D", "E", when=_ago(days=5))
        insert_user_pick(conn, "amy", batch_id="2026-05-18")
        self._done(conn, "amy", _ago(days=2))
        assert personal.eligible_people(conn, NOW) == []
        user_id = conn.execute("SELECT id FROM admin_users WHERE username = 'amy'").fetchone()[0]
        changes = [
            (
                "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, updated_at)"
                " VALUES (?, 'movie', 1, 2, ?)",
                (user_id, _ago(days=1)),
            ),
            (
                "INSERT INTO watch_dismissed (username, title_key, dismissed_at)"
                " VALUES ('amy', 'x', ?)",
                (_ago(days=1),),
            ),
            ("UPDATE watch_progress SET marked_at = ? WHERE rating_key = 'k0'", (_ago(days=1),)),
            (
                "INSERT INTO taste_portraits (user_id, portrait, made_at) VALUES (?, ?, ?)",
                (user_id, json.dumps(_PORTRAIT), _ago(days=1)),
            ),
        ]
        for sql, values in changes:
            with conn:
                conn.execute("SAVEPOINT change")
                conn.execute(sql, values)
                assert personal.eligible_people(conn, NOW) == ["amy"], sql
                conn.execute("ROLLBACK TO change")

    def test_a_person_left_without_picks_is_due_at_once(self, conn):
        for name in ("amy", "bob"):
            _plays(conn, name, "A", "B", "C", "D", "E", when=_ago(days=9))
            self._done(conn, name, _ago(days=2))
        insert_user_pick(conn, "bob", batch_id="2026-05-18")
        assert personal.eligible_people(conn, NOW) == ["amy"]

    def test_a_play_since_the_last_batch_makes_a_new_one_due(self, conn):
        _plays(conn, "amy", "A", "B", "C", "D", "E", when=_ago(days=1))
        self._done(conn, "amy", _ago(days=2))
        assert personal.eligible_people(conn, NOW) == ["amy"]

    def test_a_person_idle_for_14_days_has_none_made(self, conn):
        _plays(conn, "amy", "A", "B", "C", "D", "E", when=_ago(days=15))
        _plays(conn, "bob", "A", "B", "C", "D", "E", when=_ago(days=15))
        mark_active(conn, "bob", NOW - timedelta(days=13))
        assert personal.eligible_people(conn, NOW) == ["bob"]

    @pytest.mark.parametrize(
        ("failed_at", "due"), [("2026-05-19T23:00", True), ("2026-05-20T00:10", False)]
    )
    def test_a_person_whose_run_failed_is_tried_again_the_next_day(self, conn, failed_at, due):
        insert_settings(conn, scan_timezone="America/New_York")
        now = datetime.fromisoformat(self._at("2026-05-20T04:30"))
        _plays(conn, "amy", "A", "B", "C", "D", "E", when=(now - timedelta(hours=1)).isoformat())
        self._done(conn, "amy", self._at(failed_at), "failed")
        assert personal.eligible_people(conn, now) == (["amy"] if due else [])

    def test_the_one_longest_without_a_try_comes_first(self, conn):
        _plays(conn, "amy", "A", "B", "C", "D", "E")
        _plays(conn, "bob", "A", "B", "C", "D", "E")
        self._done(conn, "amy", _ago(days=3))
        self._done(conn, "bob", _ago(days=9))
        assert personal.eligible_people(conn, NOW) == ["bob", "amy"]

    def test_picks_people_are_those_active_here_in_14_days_with_five_titles_due_or_not(self, conn):
        # amy has fresh picks, so is not due, but counts; bob played too few.
        _plays(conn, "amy", "A", "B", "C", "D", "E", when=_ago(days=9))
        self._done(conn, "amy", _ago(days=2))
        insert_user_pick(conn, "amy", batch_id="2026-05-18")
        _plays(conn, "bob", "A", "B", "C", "D")
        # cal last played here 20 days ago; dan asked for a download and fin opened a pick since.
        for name in ("cal", "dan", "fin"):
            _person(conn, name)
            _plays(conn, name, "A", "B", "C", "D", "E", when=_ago(days=20))
        requested.record_ask(conn, "dan", "movie", 1, NOW - timedelta(days=3))
        pick = insert_user_pick(conn, "fin", batch_id="2026-04-30")
        assert record_open(conn, "fin", pick, NOW - timedelta(days=3))
        # eve only played in Plex's own apps.
        _person(conn, "eve")
        _link(conn, "eve")
        for title in "ABCDE":
            _plex_play(conn, "eve", title, _ago(days=1))
        conn.commit()
        assert sorted(personal.picks_people(conn, NOW)) == ["amy", "dan", "fin"]


class TestScan:
    @pytest.fixture
    def crowd(self, conn):
        for n in range(12):
            _person(conn, f"u{n:02}")
            _plays(conn, f"u{n:02}", "A", "B", "C", "D", "E")

    def test_at_most_ten_people_are_served(self, conn, crowd, openai):
        openai.items = [_pick("New")]
        assert personal.refresh_people(conn, None, secret_key=_KEY, clock=lambda: 0.0) == 10
        served = conn.execute("SELECT COUNT(DISTINCT username) FROM user_picks").fetchone()[0]
        assert served == 10
        # No person costs more than two calls: the proposals and one second pass.
        assert len(openai.prompts) == 20

    def test_none_is_begun_after_twenty_minutes(self, conn, crowd, openai):
        openai.items = [_pick("New")]
        times = iter([0.0, 0.0, 200.0, 1201.0])
        made = personal.refresh_people(conn, None, secret_key=_KEY, clock=lambda: next(times))
        assert made == 2

    def test_one_persons_failure_leaves_the_others_theirs(self, conn, openai, monkeypatch):
        _plays(conn, "amy", "A", "B", "C", "D", "E")
        _plays(conn, "bob", "A", "B", "C", "D", "E")
        openai.items = [_pick("New")]
        real = personal.person_plays
        calls = []

        def fail_for_amy(c, username):
            calls.append(username)
            # The first two readings decide who is due, the third makes the picks.
            if username == "amy" and calls.count("amy") == 3:
                raise RuntimeError("boom")
            return real(c, username)

        monkeypatch.setattr(personal, "person_plays", fail_for_amy)

        assert personal.refresh_people(conn, None, secret_key=_KEY) == 1

        assert (_titles(conn, "amy"), _titles(conn, "bob")) == ([], ["New"])
        statuses = conn.execute("SELECT username, status FROM user_pick_runs ORDER BY username")
        assert [tuple(r) for r in statuses] == [("amy", "failed"), ("bob", "done")]

    def test_a_person_made_picks_for_since_the_list_was_drawn_is_not_run_again(
        self, conn, openai, monkeypatch
    ):
        for name in ("amy", "bob"):
            _plays(conn, name, "A", "B", "C", "D", "E")
        openai.items = [_pick("New")]
        drawn = personal.eligible_people(conn, NOW)

        def drawn_before_amys_refresh(_conn, _now):
            # Her own refresh ends after the list was drawn, before her turn comes.
            run = user_picks.start_run(conn, "amy", "person", NOW)
            insert_user_pick(conn, "amy", title="Hers", batch_id=NOW.strftime("%Y-%m-%d"))
            user_picks.finish_run(conn, run, "done", NOW)
            return drawn

        monkeypatch.setattr(personal, "eligible_people", drawn_before_amys_refresh)
        assert personal.refresh_people(conn, None, secret_key=_KEY) == 1
        runs = conn.execute("SELECT username, requested_by FROM user_pick_runs ORDER BY id")
        assert [tuple(r) for r in runs] == [("amy", "person"), ("bob", "scan")]

    def test_without_an_openai_key_no_run_is_recorded(self, conn, openai):
        conn.execute("DELETE FROM settings WHERE key = 'openai_api_key'")
        _plays(conn, "amy", "A", "B", "C", "D", "E")
        assert personal.refresh_people(conn, None, secret_key=_KEY) == 0
        assert conn.execute("SELECT COUNT(*) FROM user_pick_runs").fetchone()[0] == 0


class TestRefreshLimits:
    def _run(self, conn, username, status, when, by="person"):
        conn.execute(
            "INSERT INTO user_pick_runs (username, requested_by, status, started_at, finished_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (username, by, status, when, None if status == "running" else when),
        )
        conn.commit()

    def test_a_refresh_that_made_picks_is_followed_by_a_week_of_waiting(self, conn):
        self._run(conn, "amy", "done", _ago(days=6, hours=23))
        assert user_picks.start_run(conn, "amy", "person", NOW) == RefreshState(
            "wait", (NOW + timedelta(hours=1)).isoformat()
        )
        assert isinstance(user_picks.start_run(conn, "bob", "person", NOW), int)

    @pytest.mark.parametrize(
        ("status", "by", "when"),
        [
            ("failed", "person", {"hours": 1}),
            ("done", "scan", {"hours": 1}),
            ("done", "person", {"days": 7}),
        ],
    )
    def test_a_failed_or_scan_run_or_one_a_week_old_holds_no_one_back(self, conn, status, by, when):
        self._run(conn, "amy", status, _ago(**when), by)
        assert isinstance(user_picks.start_run(conn, "amy", "person", NOW), int)

    def test_ten_refreshes_a_day_are_all_there_are_for_everyone(self, conn):
        for hours in range(10):
            self._run(conn, "bob", "failed", _ago(hours=hours + 1))
        assert user_picks.start_run(conn, "amy", "person", NOW) == RefreshState(
            "daily_limit", (NOW + timedelta(hours=14)).isoformat()
        )

    def test_one_persons_failures_cannot_use_up_everyones_day(self, conn):
        for hours in (1, 2, 3):
            self._run(conn, "amy", "failed", _ago(hours=hours))
        assert user_picks.start_run(conn, "amy", "person", NOW) == RefreshState(
            "daily_limit", (NOW + timedelta(hours=21)).isoformat()
        )
        assert isinstance(user_picks.start_run(conn, "bob", "person", NOW), int)

    def test_a_second_run_waits_for_the_first_but_not_for_a_dead_one(self, conn):
        self._run(conn, "amy", "running", _ago(minutes=29))
        assert user_picks.start_run(conn, "amy", "person", NOW) == RefreshState("running")
        assert user_picks.start_run(conn, "amy", "scan", NOW) == RefreshState("running")
        conn.execute("UPDATE user_pick_runs SET started_at = ?", (_ago(minutes=31),))
        conn.commit()
        assert isinstance(user_picks.start_run(conn, "amy", "person", NOW), int)


def _id(conn, username) -> int:
    return conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()[0]


def _choose(conn, username, name, *anchors, choice=1):
    found = [Anchor(title, 100 + n, "movie") for n, title in enumerate(anchors)]
    set_choice(conn, _id(conn, username), name.lower(), name, found, choice, NOW)


def _from_answers(conn, username="amy") -> bool:
    return personal.own_picks_from_answers(conn, _id(conn, username), secret_key=_KEY)


class TestPicksFromAnswers:
    """A person with too few plays has picks made from what they told in their check-in."""

    def test_what_they_told_reaches_the_prompt_and_their_picks_are_stored(self, conn, openai):
        _play(conn, "amy", "Only Film")
        save_note(conn, "amy", "Slow Nordic crime, nothing gory.", NOW)
        _choose(conn, "amy", "Quiet heists", "Lantern Job")
        _choose(conn, "amy", "Loud action", "Boom Town", choice=-1)
        openai.items = [_pick("New One")]

        assert _from_answers(conn) is True

        prompt = openai.prompts[0]
        assert "Slow Nordic crime, nothing gory." in prompt
        assert "Quiet heists (shown by: Lantern Job)" in prompt
        assert "less of" in prompt and "Loud action" in prompt
        assert "Lantern Job (movie), not played" in prompt and "Only Film" in prompt
        assert _titles(conn, "amy") == ["New One"]

    def test_a_title_they_chose_is_never_picked_for_them(self, conn, openai):
        _choose(conn, "amy", "Quiet heists", "Lantern Job")
        openai.items = [_pick("Lantern Job"), _pick("New One")]

        assert _from_answers(conn) is True
        assert _titles(conn, "amy") == ["New One"]

    @pytest.mark.parametrize(
        "why",
        ["told nothing", "picks off", "no key", "asked lately", "enough plays"],
    )
    def test_nothing_is_asked_of_the_ai_when_there_is_no_call_for_it(self, conn, openai, why):
        if why != "told nothing":
            save_note(conn, "amy", "Slow Nordic crime.", NOW)
        if why == "picks off":
            insert_settings(conn, suggestions_enabled="false")
        if why == "no key":
            conn.execute("DELETE FROM settings WHERE key = 'openai_api_key'")
            conn.commit()
        if why == "asked lately":
            run = user_picks.start_run(conn, "amy", "person", NOW - timedelta(days=1))
            user_picks.finish_run(conn, run, "done", NOW - timedelta(days=1))
        if why == "enough plays":
            _plays(conn, "amy", "A", "B", "C", "D", "E")
        openai.items = [_pick("New One")]

        assert _from_answers(conn) is False
        assert openai.prompts == []
        assert _titles(conn, "amy") == []

    def test_a_person_unknown_to_mediaman_gets_nothing(self, conn, openai):
        assert personal.own_picks_from_answers(conn, 9999, secret_key=_KEY) is False
        assert openai.prompts == []


class TestAdminSettings:
    """The numbers an admin sets in Settings, read where the picks are made."""

    @pytest.fixture
    def crowd(self, conn):
        for n in range(5):
            _person(conn, f"u{n:02}")
            _plays(conn, f"u{n:02}", "A", "B", "C", "D", "E")

    def test_a_scan_serves_as_many_people_as_the_setting_says(self, conn, crowd, openai):
        insert_settings(conn, ai_people_per_scan="3")
        openai.items = [_pick("New")]
        assert personal.refresh_people(conn, None, secret_key=_KEY, clock=lambda: 0.0) == 3

    def test_a_scan_has_time_for_every_person_the_setting_names(self, conn, crowd, openai):
        insert_settings(conn, ai_people_per_scan="3")
        openai.items = [_pick("New")]
        # Each person takes nearly the three minutes one may.
        times = iter([0.0, 0.0, 170.0, 340.0, 510.0])
        made = personal.refresh_people(conn, None, secret_key=_KEY, clock=lambda: next(times))
        assert made == 3

    def test_a_scan_stops_at_twenty_minutes_and_says_how_many_it_served(
        self, conn, crowd, openai, caplog
    ):
        insert_settings(conn, ai_people_per_scan="10")
        openai.items = [_pick("New")]
        times = iter([0.0, 0.0, 400.0, 800.0, 1200.0])
        with caplog.at_level(logging.INFO):
            made = personal.refresh_people(conn, None, secret_key=_KEY, clock=lambda: next(times))
        assert made == 3
        assert "3 of 5 people" in caplog.text

    def test_a_person_keeps_as_many_picks_as_the_setting_says(self, conn, openai):
        insert_settings(conn, ai_picks_per_person="6")
        _plays(conn, "amy", "A", "B", "C", "D", "E")
        openai.items = [_pick(f"New {n}") for n in range(9)]
        assert _make(conn, "amy") == 6

    def test_a_person_keeps_the_most_picks_the_setting_allows(self, conn, openai):
        insert_settings(conn, ai_picks_per_person="40")
        _plays(conn, "amy", "A", "B", "C", "D", "E")
        openai.items = [_pick(f"New {n}") for n in range(60)]
        assert _make(conn, "amy") == 40

    @pytest.mark.parametrize(
        ("kept", "asked"), [(None, 30), ("18", 36), ("20", 40), ("30", 60), ("40", 60)]
    )
    def test_the_model_is_asked_for_twice_the_picks_kept_from_thirty_to_sixty(
        self, conn, openai, kept, asked
    ):
        if kept:
            insert_settings(conn, ai_picks_per_person=kept)
        _plays(conn, "amy", "A", "B", "C", "D", "E")
        _make(conn, "amy")
        [own] = openai.prompts
        assert f"Suggest {asked} movies" in own and f"Return {asked} items" in own

    def test_the_history_sent_is_as_long_as_the_setting_says(self, conn, openai):
        insert_settings(conn, ai_history_titles="20")
        _plays(conn, "amy", *(f"Film {n:02}" for n in range(30)))
        _make(conn, "amy")
        [prompt] = openai.prompts
        assert "H20:" in prompt and "H21:" not in prompt


class TestRefreshSettings:
    def _run(self, conn, username, status, when):
        TestRefreshLimits._run(None, conn, username, status, when)

    def test_the_wait_between_a_persons_refreshes_follows_the_setting(self, conn):
        insert_settings(conn, ai_refresh_every_days="2")
        self._run(conn, "amy", "done", _ago(days=1, hours=23))
        assert user_picks.start_run(conn, "amy", "person", NOW) == RefreshState(
            "wait", (NOW + timedelta(hours=1)).isoformat()
        )
        conn.execute("UPDATE user_pick_runs SET started_at = ?", (_ago(days=2, hours=1),))
        conn.commit()
        assert isinstance(user_picks.start_run(conn, "amy", "person", NOW), int)

    def test_everyones_refreshes_a_day_follow_the_setting(self, conn):
        insert_settings(conn, ai_refreshes_per_day="2")
        for hours in (1, 2):
            self._run(conn, "bob", "failed", _ago(hours=hours))
        assert user_picks.start_run(conn, "amy", "person", NOW) == RefreshState(
            "daily_limit", (NOW + timedelta(hours=22)).isoformat()
        )

    def test_no_refreshes_a_day_turns_asking_off_but_leaves_the_scan_alone(self, conn):
        insert_settings(conn, ai_refreshes_per_day="0")
        assert user_picks.start_run(conn, "amy", "person", NOW) == RefreshState("off")
        assert isinstance(user_picks.start_run(conn, "amy", "scan", NOW), int)


class TestGrounded:
    """The real titles picks are chosen from, what else the model is told, and what is kept."""

    @pytest.fixture
    def tmdb(self, monkeypatch, openai):
        """A TMDB that recommends ``like`` for every title, has ``recent`` as new releases and
        knows the details of ``facts``; it does not answer a search for the model's own."""
        client = MagicMock(spec=TmdbClient)
        fake = MagicMock(like=[], recent=[], facts={}, client=client)
        client.discover.side_effect = lambda *_a, **_k: {"results": fake.recent}
        client.search_results_or_raise.side_effect = requests.ConnectionError
        client.details.return_value = None
        monkeypatch.setattr(
            "mediaman.services.media_meta.tmdb.TmdbClient.from_db", lambda *_a: client
        )
        monkeypatch.setattr(candidates, "tmdb_similar", lambda *_a, **_k: fake.like)

        def details(_client, kind, tmdb_id, **_k):
            if tmdb_id not in fake.facts:
                raise TitleNotFound("details")
            return fake.facts[tmdb_id]

        monkeypatch.setattr(candidates, "tmdb_details", details)
        return fake

    def _loved(self, conn):
        _plays(conn, "amy", "Beta", "Gamma", "Delta", "Epsilon")
        _play(conn, "amy", "Alpha", _ago(hours=1))
        conn.execute("UPDATE media_items SET tmdb_id = 1 WHERE title = 'Alpha'")
        conn.commit()

    def test_a_pick_of_the_pool_is_the_title_tmdb_gave_and_an_unconfirmed_one_is_dropped(
        self, conn, openai, tmdb
    ):
        self._loved(conn)
        insert_media_item(conn, id="h", title="Held Film", tmdb_id=12, plex_rating_key="h")
        tmdb.like = [
            {"id": 11, "title": "Night Ferry", "release_date": "2019-03-01"},
            {"id": 12, "title": "Held Film", "release_date": "2018-01-01"},
        ]
        tmdb.facts = {
            1: {"genre_refs": []},
            11: {
                "title": "Night Ferry",
                "year": 2019,
                "genres": ["Thriller"],
                "director": "Ada Lumen",
                "cast": [{"name": "Rin Oda"}],
                "runtime_min": 104,
                "overview": "A ferry crosses at night.",
            },
        }
        tie = {"because_of": ["H1"], "reason": "You watched Alpha; this has its pull."}
        openai.items = [
            {**_pick("night ferry!", year=1990), "candidate": "K1", **tie},
            {**_pick("Made Up Film"), "candidate": "", **tie},
        ]

        assert _make(conn, "amy") == 1

        [pick] = user_picks.fetch_picks(conn, "amy")
        assert (pick["title"], pick["tmdb_id"], pick["year"]) == ("Night Ferry", 11, 2019)
        sent = openai.prompts[0]
        assert '"near": "H1"' in sent and "Ada Lumen" in sent and "Rin Oda" in sent
        assert "Held Film" not in sent

    def test_recent_releases_in_the_loved_titles_genres_are_candidates(self, conn, openai, tmdb):
        self._loved(conn)
        tmdb.facts = {1: {"genre_refs": [{"genre": "thriller"}]}, 21: {"title": "Fresh Thing"}}
        tmdb.recent = [{"id": 21, "title": "Fresh Thing", "release_date": "2026-04-01"}]
        _make(conn, "amy")
        assert '"near": "new"' in openai.prompts[0]
        _, params = tmdb.client.discover.call_args.args
        assert "2025-08-01" < params["primary_release_date.gte"] < "2026-05-20"

    def test_when_tmdb_does_not_answer_the_model_is_not_asked(
        self, conn, openai, tmdb, monkeypatch
    ):
        self._loved(conn)
        monkeypatch.setattr(candidates, "tmdb_similar", _tmdb_down)
        monkeypatch.setattr(candidates, "tmdb_details", _tmdb_down)
        tmdb.client.discover.side_effect = requests.ConnectionError
        assert _make(conn, "amy") == 0
        assert openai.prompts == []
        assert conn.execute("SELECT status FROM user_pick_runs").fetchone()[0] == "failed"

    def test_the_taste_portrait_and_what_came_of_earlier_picks_are_sent(self, conn, openai):
        self._loved(conn)
        user_id = conn.execute("SELECT id FROM admin_users WHERE username = 'amy'").fetchone()[0]
        conn.execute(
            "INSERT INTO taste_portraits (user_id, portrait, made_at) VALUES (?, ?, ?)",
            (user_id, json.dumps(_PORTRAIT), _ago(days=1)),
        )
        pick = insert_user_pick(
            conn, "amy", title="Old Pick", batch_id="2026-05-01", created_at=_ago(days=19)
        )
        conn.execute("INSERT INTO user_pick_opens VALUES (?, ?)", (pick, _ago(days=18)))
        conn.commit()
        _make(conn, "amy")
        for sent in openai.prompts:
            assert "<BEGIN_TASTE_PORTRAIT>" in sent and "Quiet dramas" in sent
            assert "Old Pick (movie): opened it but never added it" in sent

    def _timed(
        self, conn, openai, tmdb, monkeypatch, *, answer_seconds: float, pool_seconds=45.0
    ) -> int:
        """Make amy's picks with finding the candidates taking its whole 45 s and the first
        answer *answer_seconds*; returns how many were stored."""
        self._loved(conn)
        tmdb.like = [{"id": 11, "title": "Night Ferry", "release_date": "2019-03-01"}]
        tmdb.facts = {1: {"genre_refs": []}, 11: {"title": "Night Ferry", "year": 2019}}
        now = [0.0]
        real_pool, real_ask = personal.candidate_pool, prompts.ask

        def slow_pool(*a, **k):
            found = real_pool(*a, **k)
            now[0] += pool_seconds
            return found

        def slow_ask(*a, **k):
            now[0] += answer_seconds
            return real_ask(*a, **k)

        monkeypatch.setattr(personal, "candidate_pool", slow_pool)
        monkeypatch.setattr(prompts, "ask", slow_ask)
        openai.items = [{**_pick("Night Ferry"), "candidate": "K1"}]
        run = user_picks.start_run(conn, "amy", "scan", NOW)
        return personal.make_picks(conn, "amy", None, run, secret_key=_KEY, clock=lambda: now[0])

    def test_a_slow_first_answer_after_the_candidates_still_leaves_time_for_the_mix_call(
        self, conn, openai, tmdb, monkeypatch
    ):
        assert self._timed(conn, openai, tmdb, monkeypatch, answer_seconds=200.0) == 1
        assert len(openai.prompts) == 2

    def test_more_picks_asked_for_give_the_first_answer_more_time(
        self, conn, openai, tmdb, monkeypatch
    ):
        insert_settings(conn, ai_picks_per_person="20")
        assert self._timed(conn, openai, tmdb, monkeypatch, answer_seconds=300.0) == 1
        assert len(openai.prompts) == 2

    @pytest.mark.parametrize(
        ("provider", "kept", "wait"), [("openai", "30", 480.0), ("anthropic", None, 600.0)]
    )
    def test_a_first_answer_just_inside_its_wait_still_gets_its_look_ups_and_the_mix_call(
        self, conn, openai, tmdb, monkeypatch, provider, kept, wait
    ):
        insert_settings(
            conn, ai_provider=provider, **({"ai_picks_per_person": kept} if kept else {})
        )
        given = []
        real = personal.enrich_recommendations

        def enrich(*a, **k):
            given.append(k["seconds"])
            return real(*a, **k)

        monkeypatch.setattr(personal, "enrich_recommendations", enrich)
        assert self._timed(conn, openai, tmdb, monkeypatch, answer_seconds=wait - 1) == 1
        assert given == [personal.ENRICH_SECONDS]
        assert len(openai.prompts) == 2

    def test_every_call_to_the_model_gets_only_what_is_left_of_the_run_s_time(
        self, conn, openai, tmdb, monkeypatch
    ):
        most = user_picks.RUN_MOST.total_seconds()
        self._timed(conn, openai, tmdb, monkeypatch, answer_seconds=100.0, pool_seconds=most - 200)
        # The first answer and the mix call each see the 100 s the run has left, though the
        # person's own time would give the mix call more.
        assert openai.left == [100.0, 100.0]

    def test_with_no_time_for_the_mix_call_the_first_answers_picks_are_kept_and_it_is_logged(
        self, conn, openai, tmdb, monkeypatch, caplog
    ):
        with caplog.at_level(logging.INFO):
            assert self._timed(conn, openai, tmdb, monkeypatch, answer_seconds=380.0) == 1
        assert len(openai.prompts) == 1
        assert "No time left for the mix call" in caplog.text

    def test_a_pick_with_no_reason_is_never_stored_and_the_intro_is_kept_with_its_run(self, conn):
        run = user_picks.start_run(conn, "amy", "scan", NOW)
        picks = [
            {"title": "Kept", "media_type": "movie", "category": "personal", "reason": "Fine."},
            {"title": "Bare", "media_type": "movie", "category": "personal", "reason": " "},
        ]
        stored = store_batch(conn, picks, NOW, username="amy", run_id=run, intro="A quiet week.")
        assert (stored, _titles(conn, "amy")) == (1, ["Kept"])
        intro = conn.execute("SELECT intro FROM user_pick_runs WHERE id = ?", (run,)).fetchone()
        assert intro[0] == "A quiet week."


def _tmdb_down(*_a, **_k):
    raise TmdbUnavailable("down")


def test_seeds_take_each_taste_lane_in_turn_and_never_a_title_rated_down():
    def played(title, tmdb_id, note="finished"):
        return PlayedTitle("movie", title, tmdb_id, "2026-05-01", False, note)

    plays = [played("A1", 1), played("A2", 2), played("B1", 3), played("Down", 4)]
    ratings = [Rating("movie", 4, -2, "Down", None), Rating("movie", 9, 2, "Rated", None)]
    seeds = candidates.seeds_of(plays, ratings, [("A1", "A2"), ("B1",)])
    assert [s.title for s in seeds] == ["A1", "B1", "A2", "Rated"]
