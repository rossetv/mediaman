"""What the file list of an NZB says beforehand of a pack nobody could tell apart."""

from __future__ import annotations

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import NamesNoEpisode
from mediaman.domain.engine.decide.types import Verdict
from mediaman.domain.engine.grab.nzb_names import names_no_episode

from .test_grabber import World

HASHES = ["3f9a1c7be20d4458", "b81e55d0c2f7496a", "0c44ab19fe3d7728"]
WORDS = ["k7Rq2mZx9LbT4w", "p3Vn8sYc1HdG6e", "x5Jw0tFa7QuK2r"]


def _nzb(*names: str) -> bytes:
    files = "".join(
        f'<file poster="p" date="1" subject="[{n}/9] - &quot;{name}&quot; yEnc (1/2)">'
        "<groups><group>alt.binaries.example</group></groups>"
        '<segments><segment bytes="1" number="1">id@example</segment></segments></file>'
        for n, name in enumerate(names, 1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<!DOCTYPE nzb PUBLIC "-//newzBin//DTD NZB 1.1//EN" "http://example.invalid/nzb.dtd">'
        f'<nzb xmlns="http://www.newzbin.com/DTD/2003/nzb">{files}</nzb>'
    ).encode()


def _videos(names) -> list[str]:
    return [f"{name}.mkv" for name in names]


@pytest.mark.parametrize("names", [HASHES, WORDS], ids=["hashes", "letters and digits"])
def test_bare_videos_under_scrambled_names_say_no_episode(names):
    listed = [*_videos(names), f"{names[0]}.vol0+1.par2", "a.nfo", "sample.mkv"]
    assert names_no_episode(_nzb(*listed))


@pytest.mark.parametrize(
    "listed",
    [
        ["Example.Show.S01E01.mkv", "Example.Show.S01E02.mkv"],
        [*_videos(HASHES), "Example.Show.S01E04.mkv"],
        [*_videos(HASHES), "Pilot.mkv"],
        ["ExampleShowS01E01x264.mkv", "ExampleShowS01E02x264.mkv"],
        ["TheOneWithTheParty.mkv", "TheOneAfterThat2.mkv"],
        [*_videos(HASHES), f"{HASHES[0]}.part01.rar"],
        _videos(HASHES[:1]),
        [f"{name}.rar" for name in HASHES],
        [],
    ],
    ids=[
        "named", "one named", "one a title", "named in one word", "titles in one word", "an archive too", "one video",
        "archives", "none",
    ],
)  # fmt: skip
def test_what_may_be_told_apart_is_sent(listed):
    assert not names_no_episode(_nzb(*listed))


def test_a_list_that_cannot_be_read_or_defines_an_entity_is_not_judged():
    assert not names_no_episode(_nzb(*_videos(HASHES))[:-40])
    bomb = _nzb(*_videos(HASHES)).replace(b'nzb.dtd">', b'nzb.dtd" [<!ENTITY a "b">]>')
    assert not names_no_episode(bomb)


@pytest.fixture
def world(conn) -> World:  # type: ignore[no-untyped-def]
    return World(conn)


def _grab(world, name, nzb):  # type: ignore[no-untyped-def]
    ctx = world.tv()
    release = world.release(ctx, name=name)
    world.sources[world.indexer_ids[0]].answers = [nzb]
    return release, lambda: world.grabber().grab(Verdict(release), ctx, origin="press")


def test_such_a_pack_is_not_sent_and_left_out_with_nothing_counted_against_it(world):  # type: ignore[no-untyped-def]
    ctx = world.tv()
    release, grab = _grab(world, "Example.Show.S01.1080p.WEB-DL-GRP", _nzb(*_videos(HASHES)))
    with pytest.raises(NamesNoEpisode, match=failures.UNNAMED):
        grab()
    assert world.client.adds == [] and world.grab_row_state() == "failed"
    assert failures.is_blocked(world.conn, ctx, release, {})
    assert world.conn.execute("SELECT COUNT(*) FROM engine_wanted_attempts").fetchone()[0] == 0
    assert world.status.get(world.indexer_ids[0]).escalation_level == 0

    # A person who picks it is told why, and not only that it is on the blocklist.
    verdict = Verdict(release, (_blocklisted(),))
    with pytest.raises(NamesNoEpisode, match=failures.UNNAMED):
        world.grabber().grab(verdict, ctx, origin="press")


def _blocklisted():  # type: ignore[no-untyped-def]
    from mediaman.domain.engine.api import RejectionKind
    from mediaman.domain.engine.decide.types import Reason, Refusal

    return Refusal(RejectionKind.BLOCKLISTED, "a download of it failed before", Reason.BLOCKLISTED)


@pytest.mark.parametrize(
    ("name", "listed"),
    [
        (
            "Example.Show.S01.1080p.WEB-DL-GRP",
            ["Example.Show.S01E01.mkv", "Example.Show.S01E02.mkv"],
        ),
        ("Example.Show.S01.1080p.WEB-DL-GRP", [f"{HASHES[0]}.part1.rar", f"{HASHES[0]}.part2.rar"]),
        ("Example.Show.S01E01.1080p.WEB-DL-GRP", _videos(HASHES[:1])),
        ("Example.Show.S01E01.1080p.WEB-DL-GRP", _videos(HASHES)),
    ],
    ids=["a named pack", "a pack in archives", "a scrambled episode", "an episode and extras"],
)
def test_any_other_release_is_sent(world, name, listed):  # type: ignore[no-untyped-def]
    _, grab = _grab(world, name, _nzb(*listed))
    grab()
    assert len(world.client.adds) == 1


def test_no_third_pack_is_taken_while_two_are_held_for_their_names_but_an_episode_is(world):  # type: ignore[no-untyped-def]
    ctx = world.tv()
    pack = world.release(ctx, name="Example.Show.S01.1080p.WEB-DL-NEW")
    for n in range(failures.PACKS_KEPT):
        assert not failures.is_blocked(world.conn, ctx, pack, {})
        grab = state.begin_grab(
            world.conn, tracking_id=f"t{n}", kind="tv", title_id=world.series, origin="retry",
            release_title=f"Example.Show.S01-{n}", now=world.now.isoformat(),
            episode_ids=world.episodes,
        )  # fmt: skip
        for to in ("queued", "downloading", "completed", "importing"):
            state.set_grab_state(world.conn, grab, to, world.now.isoformat())
        failures.set_aside(
            world.conn, grab, failures.one_name(10), now=world.now.isoformat(), keep=True
        )
    assert failures.is_blocked(world.conn, ctx, pack, {})
    assert not failures.is_blocked(world.conn, ctx, world.release(ctx), {})
