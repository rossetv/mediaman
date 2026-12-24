"""Looking at the copies on offer: all of them in order, each with every reason it is not taken."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from mediaman.domain.engine import failures, news_server, state
from mediaman.domain.engine.api import Reason, TitleKey, Unheard
from mediaman.domain.engine.grab.grabber import GONE
from mediaman.domain.engine.search import wishes
from tests.unit.domain.engine.search.everyday_home import Home, post

GOOD = "Example.Film.2019.1080p.WEB-DL.H.264-GRP"
LESS = "Example.Film.2019.720p.WEB-DL.H.264-GRP"
LARGE = "Example.Film.2019.DV.2160p.BluRay.x265-GRP"
ODD = "Example.Film.2019.1080p.WEB-DL.<b>&amp;-GRP"


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


def _film(home):
    profile = home.profile("movie", max_quality="Bluray-1080p", dolby_vision_allowed=0)
    unit = home.film(profile_id=profile)
    return _key(home, "movie", unit.title_id), unit


def _key(home, kind, row):
    table = {"movie": "engine_movies", "tv": "engine_series"}[kind]
    found = home.conn.execute(f"SELECT tmdb_id FROM {table} WHERE id = ?", (row,)).fetchone()
    return TitleKey(kind, found["tmdb_id"])


def _offers(home, key, *episode):
    return home.parts[0].offers(key, *episode)


def test_what_fits_comes_first_best_first_then_the_rest_and_nothing_of_another_title(home):
    key, _ = _film(home)
    home.indexer(post(LARGE), post(LESS), post("Another.Film.2019.1080p.WEB-DL-GRP"), post(GOOD))
    offers = _offers(home, key)
    assert [r.name for r in offers.releases] == [GOOD, LESS, LARGE]
    assert offers.unheard == ()
    large = offers.releases[-1]
    assert [r.reason for r in large.rejections] == [Reason.PICTURE, Reason.DOLBY_VISION]
    assert [r.short for r in large.rejections] == ["Quality", "Dolby Vision"]
    assert large.can_choose


def test_names_from_outside_are_passed_as_they_are(home):
    key, _ = _film(home)
    indexer = home.indexer(post(ODD))
    home.slots[indexer.id] = replace(home.slots[indexer.id], name="<i>Harbor</i>")
    (release,) = _offers(home, key).releases
    assert (release.name, release.indexer) == (ODD, "<i>Harbor</i>")


def test_an_indexer_that_does_not_answer_or_is_used_up_is_named(home):
    key, _ = _film(home)
    home.indexer(post(GOOD))
    home.indexer().error = OSError("down")
    spent = home.indexer(post(LESS), daily_query_limit=1)
    home.status.begin_query(spent.id, query_limit=1, grab_limit=None)
    offers = _offers(home, key)
    assert [r.name for r in offers.releases] == [GOOD]
    assert offers.unheard == (
        Unheard("Indexer 2", "no_answer"),
        Unheard("Indexer 3", "day_used"),
    )


def test_an_episodes_copies_are_its_own_and_the_packs_of_its_season(home):
    series = home.show(episodes=((1, 1), (1, 2)))
    one, two = "Example.Show.S01E01.1080p.WEB-DL-GRP", "Example.Show.S01E02.1080p.WEB-DL-GRP"
    pack = "Example.Show.S01.1080p.WEB-DL-GRP"
    home.indexer(post(one), post(two), post(pack, gb=3))
    names = {r.name for r in _offers(home, _key(home, "tv", series), 1, 2).releases}
    assert names == {two, pack}


def test_a_search_that_takes_something_keeps_only_the_first_of_each_rules_reasons(home):
    _, unit = _film(home)
    home.indexer(post(LARGE))
    home.press(unit)
    (kept,) = home.conn.execute("SELECT rejection FROM engine_release_candidates").fetchall()
    assert [r["reason"] for r in json.loads(kept[0])] == ["picture"]


def _chosen_and_waiting(home, name):
    """The one copy of *name* on offer, chosen by hand and waiting for room."""
    key, unit = _film(home)
    home.indexer(post(name))
    (release,) = _offers(home, key).releases
    verdict, _ = home.parts[0].verdict_for(release, by_hand=True)
    wishes.keep(home.conn, unit, verdict.candidate, home.now, picked=True, by_hand=True)
    return release


def test_a_copy_that_another_choice_keeps_out_says_that_one_waits_for_room(home):
    release = _chosen_and_waiting(home, GOOD)
    verdict, _ = home.parts[0].verdict_for(release)
    assert [r.reason for r in verdict.rejections] == [Reason.CHOICE_WAITS]
    assert "waits for room" in verdict.rejections[0].text


@pytest.mark.parametrize(
    ("name", "fetched"),
    [
        ("Example.Film.2019.AI.Upscaled.1080p.WEB-DL-GRP", True),
        ("Example.Film.2019.AI.Upscaled.1080p.WEB-DL.Passworded-GRP", False),
    ],
)
def test_a_waiting_choice_is_fetched_only_past_the_homes_own_rules(home, name, fetched):
    _chosen_and_waiting(home, name)
    (wish,) = wishes.chosen(home.conn, home.now)
    home.parts[0].take_chosen(wish)
    assert home.client.sent == ([name] if fetched else [])


@pytest.mark.parametrize(
    ("stored", "said"),
    [
        (state.REFUSED, "a person asked for another copy"),
        (state.TRIED_ANOTHER, "a person asked for another copy"),
        (GONE, "the indexer no longer had it"),
        (news_server.SET_ASIDE, "the news server had nothing of it"),
        (failures.SKIPPED, "skipped it as one it had before"),
        (failures.UNNAMED, "did not say which episode"),
        (state.OTHER_SHOW + "Another Show", "of another show"),
        (failures.NO_VIDEO, "a download of it failed before"),
    ],
)
def test_a_copy_that_failed_before_says_why(home, stored, said):
    key, unit = _film(home)
    home.indexer(post(GOOD))
    (release,) = _offers(home, key).releases
    state.add_blocklist(
        home.conn, "movie", unit.title_id, release.name, home.now.isoformat(),
        guid=release.guid, indexer_id=release.indexer_id, reason=stored,
    )  # fmt: skip

    ((rejection,),) = [r.rejections for r in _offers(home, key).releases]

    assert (rejection.reason, rejection.short) == (Reason.BLOCKLISTED, "Failed before")
    assert said in rejection.text


@pytest.mark.parametrize(
    ("stored", "offered", "reason", "short"),
    [
        (state.OTHER_SHOW + "Another Show", GOOD, Reason.BLOCKLISTED, "Failed before"),
        (
            state.OTHER_SHOW + "Another Show",
            f"{GOOD}-xpost",
            Reason.LIKE_A_WRONG_ONE,
            "Suspect copy",
        ),
        (state.REFUSED, f"{GOOD}-xpost", Reason.REPOST, "Posted again"),
    ],
    ids=["that very post", "named as a wrong download", "a refused copy again"],
)
def test_only_a_copy_that_failed_posted_again_is_called_posted_again(
    home, stored, offered, reason, short
):
    key, unit = _film(home)
    indexer = home.indexer(post(GOOD, hours=300))
    (wrong,) = _offers(home, key).releases
    state.add_blocklist(
        home.conn, "movie", unit.title_id, wrong.name, home.now.isoformat(),
        guid=wrong.guid, indexer_id=wrong.indexer_id, reason=stored, size_bytes=wrong.size_bytes,
    )  # fmt: skip
    indexer.posts = [post(offered, hours=300 if offered == GOOD else 200)]

    ((rejection,),) = [r.rejections for r in _offers(home, key).releases]

    assert (rejection.reason, rejection.short) == (reason, short)
