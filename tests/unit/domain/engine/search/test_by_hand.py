"""Choosing a copy by hand: what may be chosen, what the press fetches, and what it refuses."""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, timedelta

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import (
    HOME_RULES,
    AlreadyComing,
    ChoiceWaits,
    EpisodeRef,
    GrabRefused,
    NoRoom,
    Overrides,
    Reason,
    RejectionKind,
    SearchAgain,
    TitleKey,
)
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide.types import Refusal, Unit
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.importing.run import Importer
from mediaman.domain.engine.indexers.newznab import NewznabIndexerError
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import unwritten
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.search import runner as search_runner
from mediaman.domain.engine.search import wishes
from mediaman.domain.media_actions.releases import engine_copies_with
from mediaman.platform.db import init_db
from mediaman.web.repository import activity
from mediaman.web.repository.history import Filters, Viewer, history_page
from mediaman.web.routes.history import _build_item
from tests.helpers.fake_engine import FakeEngine
from tests.unit.domain.engine.search.everyday_home import NOW, Home, post
from tests.unit.domain.engine.search.test_few import (
    _all_arrive,
    _episodes,
    _fail,
    _hold,
    _latest_grab,
    _places,
    _play_out,
    _season,
    _under_way,
)
from tests.unit.domain.media_actions.test_swap import release, show_engine

WEB = "Example.Film.2019.1080p.WEB-DL.H.264-GRP"
OTHER = "Example.Film.2019.1080p.BluRay.x264-GRP"
LARGE = "Example.Film.2019.DV.2160p.BluRay.x265-GRP"
PACK = "Example.Show.S01.1080p.WEB-DL.H.264-GRP"

#: The reasons a person's choice overrules. A new code belongs to one of these two lists.
OVERRULED = {
    "picture", "unknown_picture", "cinema_recording", "dolby_vision", "refused_word", "language",
    "size", "too_small", "upscaled", "not_wanted", "not_an_upgrade", "same_release",
    "copy_stopped", "file_kept", "lesser_copy", "may_be_another", "passed_over", "group_doubt",
    "dead_group",
    "repost",
    "before_home", "before_aired",
    "like_a_wrong_one",
}  # fmt: skip
NEVER = {
    "unparsed", "wrong_title", "no_episode", "wrong_season", "raw_disc", "subtitle_pack",
    "hardcoded_subtitles", "three_d", "password", "program", "extras", "part_season", "sample",
    "multi_season", "not_aired", "evicted", "queued", "choice_waits", "failed_before",
    "no_spare_room", "no_room", "nothing_new",
}  # fmt: skip
#: Want of room is neither: the choice waits for it.
ROOM = {"no_space"}


@pytest.fixture
def conn(db_path, monkeypatch):
    real = sqlite3.connect
    monkeypatch.setattr(
        sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "check_same_thread": False})
    )
    made = init_db(str(db_path))
    yield made
    made.close()


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


def _live(home) -> LiveEngine:
    runner, _, grabber = home.parts
    parts = RuntimeParts(
        mode="on", connect=lambda: home.conn, runner=runner, grabber=grabber, watcher=None,
        workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    return LiveEngine(parts, clock=home.clock)


def _key(home, kind, row) -> TitleKey:
    table = {"movie": "engine_movies", "tv": "engine_series"}[kind]
    found = home.conn.execute(f"SELECT tmdb_id FROM {table} WHERE id = ?", (row,)).fetchone()
    return TitleKey(kind, found["tmdb_id"])


def _film(home):
    profile = home.profile("movie", max_quality="Bluray-1080p", dolby_vision_allowed=0)
    return _key(home, "movie", home.film(profile_id=profile).title_id)


def _look(home):
    wishes.search_again(home.conn, home.now, home.parts[0].take_chosen)


def _full(monkeypatch, *, removable: bool):
    """The disk has no room; older titles can make some, or cannot."""
    monkeypatch.setattr(unwritten, "free_on", lambda _folder: 0)
    most = 10**15 if removable else -1
    monkeypatch.setattr(allowance, "room_after_removals", lambda *_args: lambda _slots: most)


def _freed(monkeypatch):
    monkeypatch.setattr(unwritten, "free_on", lambda _folder: 500 * 1024**3)


def _refuses(monkeypatch, reason):
    real = search_runner.evaluate

    def with_it(*args, **kwargs):
        verdict = real(*args, **kwargs)
        more = Refusal(RejectionKind.PROFILE, "because", reason)
        return type(verdict)(verdict.candidate, (*verdict.rejections, more))

    monkeypatch.setattr(search_runner, "evaluate", with_it)


def _activity(home):
    viewer = Viewer(1, "alex", "2026-01-01", is_admin=True)
    entries = history_page(home.conn, viewer, Filters(action="downloads")).entries
    said = []
    for entry in entries:
        if isinstance(entry, activity.Outcome):
            said.append((entry.before, entry.title, entry.why))
        else:
            item = _build_item(entry)
            said.append((item["action"], item["line_title"], item["summary"]))
    return said


@pytest.mark.parametrize("newer", ["fetched at once", "waits too"])
def test_activity_says_a_waiting_choice_gave_way_to_a_newer_one(home, monkeypatch, newer):
    key = _film(home)
    home.indexer(post(WEB), post(OTHER))
    live = _live(home)
    releases = {r.name: r for r in live.offers(key).releases}
    with monkeypatch.context() as patched:
        _full(patched, removable=True)
        live.choose(key, releases[WEB].id)
        if newer == "waits too":
            live.choose(key, releases[OTHER].id)
    if newer == "fetched at once":
        live.choose(key, releases[OTHER].id)

    chose = [("copy_chosen", "Example Film", name) for name in (WEB, OTHER)]
    gave_way = ("copy_given_up", "Example Film", "You chose another")
    assert sorted(_activity(home)) == sorted([*chose, gave_way])


def test_activity_says_a_choice_waited_a_day_for_room_in_vain(home, monkeypatch):
    key = _film(home)
    home.indexer(post(WEB))
    live = _live(home)
    _full(monkeypatch, removable=True)
    (listed,) = live.offers(key).releases
    live.choose(key, listed.id)
    home.now += timedelta(days=1, hours=1)

    _look(home)

    gave_up = ("copy_given_up", "Example Film", "There was no room for it in a day")
    assert gave_up in _activity(home)


def test_every_reason_has_a_decision():
    codes = {reason.value for reason in Reason}
    assert codes == OVERRULED | NEVER | ROOM
    assert {reason.value for reason in HOME_RULES} == OVERRULED


@pytest.mark.parametrize("reason", [r for r in Reason if r.value not in ROOM])
def test_a_reason_is_overruled_at_every_door_or_at_none(home, monkeypatch, reason):
    key = _film(home)
    home.indexer(post(WEB))
    live = _live(home)
    (listed,) = live.offers(key).releases
    may = reason.value in OVERRULED
    with monkeypatch.context() as patched:
        _refuses(patched, reason)
        # One of another title's is not listed at all.
        for offered in live.offers(key).releases:
            assert offered.can_choose is may
        _full(patched, removable=True)
        if not may:
            with pytest.raises(GrabRefused):
                live.choose(key, listed.id)
            assert live.queue()[0].unfetched is False
        else:
            assert live.choose(key, listed.id).waits_for_room
    _freed(monkeypatch)
    if not may:
        # It waits from before the rule came.
        with monkeypatch.context() as patched:
            _full(patched, removable=True)
            live.choose(key, listed.id)
        _freed(monkeypatch)
    _refuses(monkeypatch, reason)
    _look(home)
    assert home.client.sent == ([WEB] if may else [])
    assert wishes.chosen(home.conn, home.now) == []


def test_a_copy_nothing_would_take_waits_for_room_and_is_then_fetched(home, monkeypatch):
    key = _film(home)
    home.indexer(post(LARGE))
    live = _live(home)
    with monkeypatch.context() as patched:
        _full(patched, removable=True)
        (listed,) = live.offers(key).releases
        assert (listed.can_choose, listed.waits_for_room) == (True, True)
        assert Reason.NO_SPACE not in [r.reason for r in listed.rejections]
        choice = live.choose(key, listed.id)
        assert choice.waits_for_room
        assert live.choose(key, listed.id) == choice
        home.parts[1].poll()
        home.search_due()
    _freed(monkeypatch)
    assert home.client.sent == []
    _look(home)
    assert home.client.sent == [LARGE]
    assert [q.ref for q in live.queue()] == [choice.ref]


def test_where_no_room_can_be_made_the_copy_is_refused_and_nothing_kept(home, monkeypatch):
    key = _film(home)
    home.indexer(post(WEB))
    live = _live(home)
    _full(monkeypatch, removable=False)
    (listed,) = live.offers(key).releases
    assert [(r.reason, r.short) for r in listed.rejections] == [(Reason.NO_ROOM, "No room")]
    assert (listed.can_choose, listed.waits_for_room) == (False, False)
    with pytest.raises(NoRoom):
        live.choose(key, listed.id)
    assert wishes.chosen(home.conn, home.now) == []


def test_two_presses_at_once_fetch_one_copy(home):
    key = _film(home)
    indexer = home.indexer(post(WEB))
    live = _live(home)
    (listed,) = live.offers(key).releases
    second: list = []
    fetch = indexer.fetch_nzb
    presses = threading.Thread(target=lambda: second.append(live.choose(key, listed.id)))

    def while_it_is_fetched(url):
        if not presses.ident:
            presses.start()
            presses.join(0.2)
        return fetch(url)

    indexer.fetch_nzb = while_it_is_fetched
    first = live.choose(key, listed.id)
    presses.join(5)
    assert second == [first]
    assert home.client.sent == [WEB]


def test_another_copy_is_refused_while_one_downloads(home):
    key = _film(home)
    home.indexer(post(WEB), post(OTHER))
    live = _live(home)
    releases = {r.name: r for r in live.offers(key).releases}
    choice = live.choose(key, releases[WEB].id)
    with pytest.raises(AlreadyComing) as coming:
        live.choose(key, releases[OTHER].id)
    assert (coming.value.release, coming.value.ref) == (WEB, choice.ref)


def test_a_household_pick_gives_way_to_a_choice_that_waits(home, monkeypatch):
    key = _film(home)
    home.indexer(post(WEB), post(OTHER))
    live = _live(home)
    releases = {r.name: r for r in live.offers(key).releases}
    _full(monkeypatch, removable=True)
    live.choose(key, releases[WEB].id)
    with pytest.raises(ChoiceWaits):
        live.grab(releases[OTHER], replace_existing=True, picked=True, waits=True)


def test_an_id_not_of_what_was_asked_or_no_longer_held_is_refused(home):
    series = home.show(episodes=((1, 1), (1, 2)))
    key = _key(home, "tv", series)
    home.indexer(post("Example.Show.S01E01.1080p.WEB-DL.H.264-GRP"))
    live = _live(home)
    (listed,) = live.offers(key, 1, 1).releases
    for copy_id, episode in (("0" * 16, 1), (listed.id, 2)):
        with pytest.raises(SearchAgain):
            live.choose(key, copy_id, 1, episode)
    home.now += search_runner.CANDIDATES_KEPT + timedelta(minutes=1)
    with pytest.raises(SearchAgain):
        live.choose(key, listed.id, 1, 1)
    assert home.client.sent == []


@pytest.mark.parametrize(("asked", "taken"), [(3, [3, 4]), (1, [1, 3, 4]), (None, [1, 2, 3, 4])])
def test_a_chosen_pack_brings_what_was_asked_for_and_the_missing_episodes(home, asked, taken):
    have = {n: f"Example.Show.S01E0{n}.720p.WEB-DL.H.264-GRP" for n in (1, 2)}
    series = home.show(episodes=((1, 1), (1, 2), (1, 3), (1, 4)), have=have)
    key = _key(home, "tv", series)
    home.indexer(post(PACK, gb=8))
    live = _live(home)
    (listed,) = live.offers(key, 1, asked).releases
    live.choose(key, listed.id, 1, asked)
    (coming,) = [q for q in live.queue() if q.release_name == PACK]
    assert [e.number for e in coming.episodes] == taken
    assert coming.replaces_existing is (asked != 3)


def test_an_unaired_episodes_post_cannot_be_chosen(home):
    series = home.show(episodes=((1, 1),))
    store.add_episode(home.conn, series, 1, 2, air_date_utc=(NOW + timedelta(days=9)).isoformat())
    home.conn.commit()
    key = _key(home, "tv", series)
    home.indexer(post("Example.Show.S01E02.1080p.WEB-DL.H.264-GRP"))
    live = _live(home)
    (listed,) = live.offers(key, 1, 2).releases
    assert not listed.can_choose
    with pytest.raises(GrabRefused):
        live.choose(key, listed.id, 1, 2)
    assert home.client.sent == []


def test_the_stand_in_gives_reasons_a_page_can_be_tested_on():
    fake: FakeEngine = show_engine()
    key = TitleKey("tv", 700)
    fake.offer(release(key, "Show.S01E06.DV.2160p", episodes=(EpisodeRef(1, 6),), dv=True))
    fake.set_overrides(key, Overrides(dolby_vision_allowed=False))
    fake.make_room(1, removable=10**15)
    (listed,) = [r for r in fake.offers(key, 1, 6).releases if r.name == "Show.S01E06.DV.2160p"]
    assert [(r.reason, bool(r.text), r.short) for r in listed.rejections] == [
        (Reason.DOLBY_VISION, True, "Dolby Vision")
    ]
    assert listed.can_choose and listed.waits_for_room
    choice = fake.choose(key, listed.id, 1, 6)
    assert choice.waits_for_room
    assert fake.choose(key, listed.id, 1, 6) == choice

    fake.make_room(1, removable=1)
    (listed,) = [r for r in fake.offers(key, 1, 6).releases if r.name == "Show.S01E06.DV.2160p"]
    assert not listed.can_choose and Reason.NO_ROOM in [r.reason for r in listed.rejections]


E01 = "Example.Show.S01E01.1080p.WEB-DL.H.264-GRP"
E01_OTHER = "Example.Show.S01E01.1080p.BluRay.x264-GRP"
DOUBLE = "Example.Show.S01E01E02.1080p.WEB-DL.H.264-GRP"


def test_a_copy_of_an_episode_that_is_there_can_be_chosen_from_its_season(home):
    have = {1: "Example.Show.S01E01.720p.WEB-DL.H.264-GRP"}
    key = _key(home, "tv", home.show(episodes=((1, 1), (1, 2)), have=have))
    home.indexer(post(E01))
    live = _live(home)
    (listed,) = live.offers(key, 1).releases
    live.choose(key, listed.id, 1)
    (coming,) = [q for q in live.queue() if q.release_name == E01]
    assert [e.number for e in coming.episodes] == [1]
    assert coming.replaces_existing


@pytest.mark.parametrize(
    ("first", "then", "episode"),
    [(E01, E01_OTHER, None), (E01.replace("E01", "E02"), DOUBLE, 1)],
    ids=["from the season", "a post that also holds the one coming"],
)
def test_a_copy_of_what_is_downloading_is_answered_with_that_download(home, first, then, episode):
    key = _key(home, "tv", home.show(episodes=((1, 1), (1, 2))))
    home.indexer(post(first), post(then))
    live = _live(home)
    releases = {r.name: r for r in live.offers(key, 1).releases}
    choice = live.choose(key, releases[first].id, 1)
    with pytest.raises(AlreadyComing) as coming:
        live.choose(key, releases[then].id, 1, episode)
    assert coming.value.ref == choice.ref


def test_a_pack_that_brings_a_missing_episode_is_not_called_no_better(home):
    have = {1: "Example.Show.S01E01.1080p.WEB-DL.H.264-GRP"}
    key = _key(home, "tv", home.show(episodes=((1, 1), (1, 2)), have=have))
    home.indexer(post("Example.Show.S01.720p.WEB-DL.H.264-GRP", gb=3))
    live = _live(home)

    def reasons(*episode):
        (listed,) = live.offers(key, 1, *episode).releases
        return [r.reason for r in listed.rejections]

    assert Reason.NOT_AN_UPGRADE not in reasons()
    assert Reason.NOT_AN_UPGRADE not in reasons(2)
    assert Reason.NOT_AN_UPGRADE in reasons(1)


def _arrives(home, ref: str, release: str, disk, episodes=(1, 2, 3)) -> None:
    """The season download *ref* is done, with a video for each of *episodes*, and is put in."""
    (grab,) = home.conn.execute("SELECT id FROM engine_grabs WHERE tracking_id = ?", (ref,))
    state.set_grab_state(home.conn, grab["id"], "completed", home.now.isoformat())
    job = disk / "tv" / ".mediaman-incoming" / "mm-tv" / "job"
    job.mkdir(parents=True)
    for n in episodes:
        (job / f"{release.replace('S01', f'S01E0{n}')}.mkv").write_bytes(b"new")
    done = DownloadJob(
        client_id="1", tracking_id=ref, name="job", status=JobStatus.COMPLETED, category="mm-tv",
        total_bytes=0, remaining_bytes=0, in_history=True,
    )  # fmt: skip
    importer = Importer(
        lambda: home.conn, clock=lambda: home.now.isoformat(), read=lambda _: 3000.0
    )
    importer.import_job(done, str(job))


@pytest.mark.parametrize(
    ("have", "pack", "replaced"),
    [
        ({1: "1080p.WEB-DL"}, "720p.WEB-DL", []),
        ({1: "720p.HDTV"}, "1080p.WEB-DL", [1]),
        ({1: "1080p.BluRay", 2: "720p.HDTV"}, "1080p.WEB-DL", [2]),
        ({1: "720p.WEB-DL"}, "GERMAN.1080p.WEB-DL", []),
        ({1: "1080p.WEB-DL", 2: "1080p.WEB-DL", 3: "1080p.WEB-DL"}, "720p.WEB-DL", [1, 2, 3]),
        ({1: "720p.WEB-DL"}, "DV.1080p.WEB-DL", []),
        ({1: "720p.WEB-DL"}, "1080p.WEB-DL.TINY", []),
    ],
    ids=["worse", "better", "mixed", "another language", "all here", "dolby vision", "very small"],
)
def test_a_season_pack_takes_the_missing_episodes_and_the_files_it_betters(
    home, monkeypatch, tmp_path, have, pack, replaced
):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    files = {n: f"Example.Show.S01E0{n}.{of}.H.264-GRP" for n, of in have.items()}
    series = home.show(
        episodes=((1, 1), (1, 2), (1, 3)), have=files, original_language="en", runtime_minutes=50,
        profile_id=home.profile("tv", dolby_vision_allowed=0),
    )  # fmt: skip
    path = home.conn.execute("SELECT path FROM engine_series WHERE id = ?", (series,)).fetchone()
    old = {n: tmp_path / "tv" / path[0] / "Season 1" / f"{name}.mkv" for n, name in files.items()}
    for file in old.values():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"old")
    release = f"Example.Show.S01.{pack.removesuffix('.TINY')}.H.264-GRP"
    home.indexer(post(release, gb=0.9 if pack.endswith("TINY") else 3))
    live = _live(home)
    key = _key(home, "tv", series)
    (listed,) = live.offers(key, 1).releases

    choice = live.choose(key, listed.id, 1)
    _arrives(home, choice.ref, release, tmp_path)

    assert [n for n, file in old.items() if not file.exists()] == replaced
    brought = home.conn.execute(
        "SELECT e.episode_number FROM engine_episodes e"
        " JOIN engine_episode_files f ON f.id = e.file_id WHERE f.imported_from_grab_id IS NOT NULL"
    )
    missing = {1, 2, 3} - set(have)
    assert {row[0] for row in brought} == missing | set(replaced)


def test_an_episodes_last_choice_is_not_a_season_copy_that_left_it(home):
    have = {1: "Example.Show.S01E01.1080p.WEB-DL.H.264-GRP"}
    key = _key(home, "tv", home.show(episodes=((1, 1), (1, 2)), have=have))
    home.indexer(post("Example.Show.S01.720p.WEB-DL.H.264-GRP", gb=3))
    live = _live(home)
    (listed,) = live.offers(key, 1).releases
    live.choose(key, listed.id, 1)
    assert live.last_choice(key, 1, 1) is None
    assert live.last_choice(key, 1, 2).release == listed.name


def test_activity_says_a_chosen_copy_failed_with_no_other_to_fetch(home):
    key = _film(home)
    home.indexer(post(WEB))
    live = _live(home)
    (listed,) = live.offers(key).releases
    live.choose(key, listed.id)

    (grab,) = home.conn.execute("SELECT id FROM engine_grabs").fetchone()
    state.set_grab_state(home.conn, grab, "downloading", home.now.isoformat())
    why = "the files could not be repaired"
    # Nothing else is looked for here: the search would run beside the test, on its connection.
    failures.release_failed(
        home.conn, grab, why, now=home.now.isoformat(), next_release=lambda _unit: None
    )

    said = f"{WEB}: the files could not be repaired"
    assert ("The chosen copy of", "Example Film", said) in _activity(home)


def test_the_stand_in_leaves_the_files_there_while_the_season_lacks_an_episode():
    fake: FakeEngine = show_engine()
    key = TitleKey("tv", 700)
    (pack,) = [r for r in fake.offers(key, 1).releases if r.season_pack]
    fake.choose(key, pack.id, 1)
    (coming,) = [q for q in fake.queue() if q.release_name]
    assert [e.number for e in coming.episodes] == [1, 2, 3, 4, 5, 6]


#: What is said of one file, which is weighed episode by episode, or of the room. Any other reason
#: against a pack, one added later too, leaves every file that is there.
OF_ONE_FILE = {
    "not_an_upgrade", "same_release", "copy_stopped", "file_kept", "passed_over", "no_space",
    "no_spare_room",
}  # fmt: skip


@pytest.mark.parametrize("reason", list(Reason))
def test_a_pack_with_anything_against_it_takes_only_what_is_missing(home, monkeypatch, reason):
    have = {1: "Example.Show.S01E01.720p.HDTV.H.264-GRP"}
    key = _key(home, "tv", home.show(episodes=((1, 1), (1, 2)), have=have))
    home.indexer(post(PACK, gb=8))
    live = _live(home)
    (listed,) = live.offers(key, 1).releases
    _refuses(monkeypatch, reason)

    take = home.parts[0].chosen_copy(key, listed.id, 1, None)

    expected = [1, 2] if reason.value in OF_ONE_FILE else [2]
    assert [e.number for e in take.release.takes] == expected
    assert [e.number for e in take.release.replaces] == expected[:-1]


# --- Beside the automatic rules ----------------------------------------------


def _chosen_of(live, key, season, episode, group: str) -> str:
    offered = live.offers(key, season, episode).releases
    (listed,) = [r for r in offered if r.name.endswith(f"-{group}")]
    assert listed.can_choose
    live.choose(key, listed.id, season, episode)
    return listed.name


def _long_season(home, count: int = 8, *more):
    """A season of which four are on their way and the rest waits, and its key."""
    indexer = home.indexer(*_season(1, count), *more)
    show = home.show(episodes=_episodes((1, count)))
    _hold(home)
    home.press(Unit("tv", show, 1))
    assert _places(_under_way(home)) == ["S01E01", "S01E02", "S01E03", "S01E04"]
    return indexer, show, _key(home, "tv", show)


def test_a_copy_chosen_by_hand_does_not_wait_for_one_of_the_four_downloads(home):
    _, _, key = _long_season(home, 8, *_season(1, 8, "BRAVO"))

    name = _chosen_of(_live(home), key, 1, 7, "BRAVO")

    assert _under_way(home)[4:] == [name]
    _all_arrive(home)
    assert sorted(_places(home.client.sent)) == [f"S01E{e:02d}" for e in range(1, 9)]


def test_a_copy_of_a_left_out_group_can_be_chosen_by_hand(home):
    home.indexer(*_season(1, 14))
    show = home.show(episodes=_episodes((1, 14)))
    _hold(home)
    home.press(Unit("tv", show, 1))
    _play_out(home, "ALPHA")
    tried = set(_places(home.client.sent))
    left = next(e for e in range(1, 15) if f"S01E{e:02d}" not in tried)
    live = _live(home)
    key = _key(home, "tv", show)
    (listed,) = live.offers(key, 1, left).releases
    assert [r.reason for r in listed.rejections] == [Reason.DEAD_GROUP]

    name = _chosen_of(live, key, 1, left, "ALPHA")

    assert home.client.sent[-1] == name


def test_a_refused_repost_can_be_chosen_by_hand(home):
    indexer = home.indexer(post(WEB, hours=300))
    key = _film(home)
    (row,) = home.conn.execute("SELECT id FROM engine_movies").fetchone()
    film = Unit("movie", row)
    home.press(film)
    _fail(home, WEB)
    indexer.posts = [post(f"{WEB}-xpost", hours=200)]
    home.press(film)
    assert home.client.sent == [WEB]

    name = _chosen_of(_live(home), key, None, None, "GRP-xpost")

    assert home.client.sent == [WEB, name]


def test_what_waits_in_line_takes_no_other_copy_of_what_a_choice_waits_for(home, monkeypatch):
    big = post("Example.Show.S01E07.1080p.WEB-DL.x264-BRAVO", gb=600, hours=300)
    _, _, key = _long_season(home, 8, big)
    monkeypatch.setattr(allowance, "room_after_removals", lambda *_a: lambda _slots: 10**15)
    _chosen_of(_live(home), key, 1, 7, "BRAVO")

    _all_arrive(home)

    assert sorted(_places(home.client.sent)) == [f"S01E{e:02d}" for e in (1, 2, 3, 4, 5, 6, 8)]


@pytest.mark.parametrize("fails", ["the download failed", "deleted HEALTH"])
def test_a_chosen_copy_that_fails_has_one_replacement(home, fails):
    spares = [c for group in ("BRAVO", "CHARLIE", "DELTA") for c in _season(1, 8, group)]
    _, _, key = _long_season(home, 8, *spares)
    name = _chosen_of(_live(home), key, 1, 7, "BRAVO")
    before = len(home.client.sent)

    _fail(home, name, fails)

    assert _places(home.client.sent[before:]) == ["S01E07"]
    _all_arrive(home)
    assert _places(home.client.sent).count("S01E07") == 2


@pytest.mark.parametrize(
    ("unfollowed", "asked", "taken"),
    [((1,), 2, [2, 3]), ((1, 2, 3), 2, [2]), ((1, 2, 3), None, [1, 2, 3])],
    ids=["an episode beside it", "the season", "the whole season asked for"],
)
def test_a_pack_brings_nothing_unfollowed_that_was_not_asked_for(home, unfollowed, asked, taken):
    series = home.show(episodes=((1, 1), (1, 2), (1, 3)))
    home.conn.executemany(
        "UPDATE engine_episodes SET monitored = 0 WHERE episode_number = ?",
        [(n,) for n in unfollowed],
    )
    home.conn.commit()
    home.indexer(post(PACK, gb=8))
    live = _live(home)
    key = _key(home, "tv", series)
    (listed,) = live.offers(key, 1, asked).releases

    choice = live.choose(key, listed.id, 1, asked)

    (coming,) = [q for q in live.queue() if q.release_name == PACK]
    for said in (listed.takes, choice.takes, coming.episodes):
        assert [e.number for e in said] == taken


def _split_season(home, first: str, pack: str = "720p.WEB-DL") -> TitleKey:
    """A season of three, the last posted with the next one: E01 (*first*) and E02 are here."""
    have = {1: f"Example.Show.S01E01.{first}.H.264-GRP", 2: E02_HERE}
    series = home.show(episodes=((1, 1), (1, 2), (1, 3)), have=have, original_language="en")
    home.conn.execute(
        "UPDATE engine_episodes SET scene_season = 2, scene_episode = 1 WHERE episode_number = 3"
    )
    home.conn.commit()
    home.indexer(post(f"Example.Show.S01.{pack}.H.264-GRP", gb=3))
    return _key(home, "tv", series)


E02_HERE = "Example.Show.S01E02.1080p.WEB-DL.H.264-GRP"


def test_a_pack_that_would_bring_nothing_cannot_be_chosen(home):
    key = _split_season(home, "1080p.WEB-DL")
    live = _live(home)

    (listed,) = live.offers(key, 1).releases

    assert (listed.can_choose, listed.takes, listed.replaces) == (False, (), ())
    assert [r.short for r in listed.rejections if r.reason == "nothing_new"] == ["Nothing new"]
    with pytest.raises(GrabRefused, match="nothing that is missing"):
        live.choose(key, listed.id, 1)
    assert home.client.sent == []


def test_a_pack_that_brings_nothing_by_hand_is_still_offered_for_its_language(home):
    key = _split_season(home, "1080p.WEB-DL", "GERMAN.720p.WEB-DL")
    live = _live(home)

    found = engine_copies_with(live.search_releases(key, 1), "de")

    assert [r.name for r in found] == ["Example.Show.S01.GERMAN.720p.WEB-DL.H.264-GRP"]
    (listed,) = live.offers(key, 1).releases
    assert not listed.can_choose


def test_a_pack_without_the_missing_episode_takes_only_the_files_it_betters(home):
    key = _split_season(home, "720p.HDTV")
    live = _live(home)

    (listed,) = live.offers(key, 1).releases
    choice = live.choose(key, listed.id, 1)

    assert [e.number for e in listed.takes] == [e.number for e in choice.takes] == [1]


def test_the_stand_in_refuses_a_pack_that_would_bring_nothing():
    fake: FakeEngine = show_engine()
    key = TitleKey("tv", 700)
    both = (EpisodeRef(1, 7), EpisodeRef(1, 8))
    fake.offer(release(key, "Show.S01.1080p", episodes=both, season_pack=True))

    (listed,) = [r for r in fake.offers(key, 1).releases if r.name == "Show.S01.1080p"]
    (found,) = [r for r in fake.search_releases(key, 1) if r.name == "Show.S01.1080p"]
    assert Reason.NOTHING_NEW not in [r.reason for r in found.rejections]

    assert (listed.can_choose, listed.takes) == (False, ())
    with pytest.raises(GrabRefused):
        fake.choose(key, listed.id, 1)


def _ends(home, name: str, reason: str, *, blamed: bool, look: bool = True) -> None:
    home.now += timedelta(minutes=1)
    grab, at = _latest_grab(home, name)["id"], home.now.isoformat()
    state.set_grab_state(home.conn, grab, "downloading", at)
    if blamed:
        failures.release_failed(home.conn, grab, reason, now=at)
    else:
        failures.blameless(home.conn, grab, reason, now=at)
    home.run_waiting()
    if look:
        _look(home)


@pytest.mark.parametrize("blamed", [True, False], ids=["a full disk", "a stall"])
def test_a_chosen_copy_that_ended_through_no_fault_of_its_own_is_fetched_again(home, blamed):
    key = _film(home)
    home.indexer(post(LARGE), post(WEB))
    live = _live(home)
    (listed,) = [r for r in live.offers(key).releases if r.name == LARGE]
    live.choose(key, listed.id)

    reason = failures.CUT_SHORT if blamed else failures.STOOD_STILL
    _ends(home, LARGE, reason, blamed=blamed)
    assert home.client.sent == [LARGE, LARGE]
    assert "failed" not in " ".join(before for before, _, _ in _activity(home))
    _ends(home, LARGE, reason, blamed=blamed)

    # Cut short twice it was posted so: the search goes on without it.
    assert home.client.sent == [LARGE, LARGE, WEB if blamed else LARGE]


def test_a_choice_that_could_not_be_fetched_at_first_is_still_the_choice(home):
    key = _film(home)
    indexer = home.indexer(post(LARGE), post(WEB))
    live = _live(home)
    (listed,) = [r for r in live.offers(key).releases if r.name == LARGE]
    live.choose(key, listed.id)
    _ends(home, LARGE, failures.STOOD_STILL, blamed=False, look=False)
    indexer.nzb_error = NewznabIndexerError("no answer")
    _look(home)
    indexer.nzb_error = None
    home.now += timedelta(hours=1)
    _look(home)
    assert home.client.sent == [LARGE, LARGE]

    _ends(home, LARGE, failures.STOOD_STILL, blamed=False)

    assert home.client.sent == [LARGE, LARGE, LARGE]


@pytest.mark.parametrize(
    ("mark", "pack"), [(None, "1080p.WEB-DL"), ("asked", "480p.WEB-DL")], ids=["good", "wrong"]
)
def test_a_pack_chosen_for_a_season_leaves_a_file_whose_number_the_guide_dropped(home, mark, pack):
    have = {n: f"Example.Show.S01E0{n}.720p.HDTV.H.264-GRP" for n in (1, 2, 3)}
    series = home.show(episodes=((1, 1), (1, 2), (1, 3)), have=have)
    home.conn.execute(
        "UPDATE engine_episodes SET gone_from_source_at = ? WHERE episode_number = 3",
        (NOW.isoformat(),),
    )
    home.conn.execute(
        "UPDATE engine_episode_files SET other_show_state = ? WHERE id ="
        " (SELECT file_id FROM engine_episodes WHERE episode_number = 3)",
        (mark,),
    )
    home.conn.commit()
    home.indexer(post(f"Example.Show.S01.{pack}.H.264-GRP", gb=3))
    key = _key(home, "tv", series)
    live = _live(home)
    (listed,) = live.offers(key, 1).releases

    choice = live.choose(key, listed.id, 1)

    assert [e.number for e in listed.takes] == [e.number for e in choice.takes] == [1, 2]


@pytest.mark.parametrize(
    ("reason", "blamed", "said", "sent"),
    [
        (failures.CUT_SHORT, True, "didn’t arrive, so it was fetched again", LARGE),
        (failures.STOOD_STILL, False, "didn’t arrive, so it was fetched again", LARGE),
        ("the files could not be repaired", True, "was no good", WEB),
    ],
    ids=["a full disk", "a lost job", "a bad copy"],
)
def test_activity_blames_a_chosen_copy_only_for_its_own_fault(home, reason, blamed, said, sent):
    key = _film(home)
    home.indexer(post(LARGE), post(WEB))
    live = _live(home)
    (listed,) = [r for r in live.offers(key).releases if r.name == LARGE]
    live.choose(key, listed.id)

    _ends(home, LARGE, reason, blamed=blamed)

    assert home.client.sent == [LARGE, sent]
    viewer = Viewer(1, "alex", "2026-01-01", is_admin=True)
    lines = activity.outcomes(home.conn, viewer, UTC)
    assert [line.after for line in lines if line.before == "The chosen copy of"] == [said]


@pytest.mark.parametrize(
    ("second", "found", "said"),
    [
        (failures.CUT_SHORT, True, "didn’t arrive, so another was fetched"),
        (failures.CUT_SHORT, False, "didn’t arrive"),
        ("the files could not be repaired", True, "was no good, so another was fetched"),
        ("the files could not be repaired", False, "was no good"),
    ],
    ids=["cut short again", "cut short, none yet", "bad", "bad, none yet"],
)
def test_activity_tells_what_became_of_the_second_try(home, second, found, said):
    key = _film(home)
    home.indexer(post(LARGE), post(WEB))
    live = _live(home)
    (listed,) = [r for r in live.offers(key).releases if r.name == LARGE]
    live.choose(key, listed.id)
    _ends(home, LARGE, failures.CUT_SHORT, blamed=True)

    home.now += timedelta(minutes=1)
    grab, at = _latest_grab(home, LARGE)["id"], home.now.isoformat()
    state.set_grab_state(home.conn, grab, "downloading", at)

    def next_release(unit):
        if found:
            home.parts[0].retry_next(unit, asked=False)

    failures.release_failed(home.conn, grab, second, now=at, next_release=next_release)

    viewer = Viewer(1, "alex", "2026-01-01", is_admin=True)
    lines = activity.outcomes(home.conn, viewer, UTC)
    assert [line.after for line in lines if line.before == "The chosen copy of"] == [
        said,
        "didn’t arrive, so it was fetched again",
    ]
