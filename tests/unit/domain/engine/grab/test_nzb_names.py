"""What the file list of an NZB says beforehand of a pack nobody could tell apart."""

from __future__ import annotations

import tracemalloc

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import NamesNoEpisode
from mediaman.domain.engine.decide.types import Verdict
from mediaman.domain.engine.grab.nzb_names import names_no_episode

from .test_grabber import World

HASHES = ["3f9a1c7be20d4458", "b81e55d0c2f7496a", "0c44ab19fe3d7728"]
WORDS = ["k7Rq2mZx9LbT4wQ8nV", "p3Vn8sYc1HdG6tR2bK", "x5Jw0tFa7QuK2rM9dS"]
LOWER = ["q7k2m9x4b8t3w6z1n5", "h3v8c1r6y2j9f4p7d0", "l5g0s7u3a8o1i6k2m9"]
UUIDS = [f"3f9a1c7b-e20d-4458-b81e-55d0c2f7496{n}" for n in range(3)]
#: How ordinary releases name their videos, each as two episodes of a pack.
ORDINARY = [
    "Example.Show.S01E0{}.1080p.WEB-DL.x264-GRP", "Example Show - 1x0{} - Pilot",
    "example_show_s01e0{}_720p", "Example-E0{}-720p-x264", "Example-Part0{}-1080p-h264",
    "Example-S01E0{}-1080p", "ExampleShowS01E0{}x264", "ExampleShowE0{}720pHDTVx264",
    "TheOneWithHBO4K2160pWEBh265Part{}", "Episode{}", "ep0{}", "E0{}", "0{}", "10{}",
    "[Group] Example Show - 0{} [A1B2C3D4]", "Example Show 0{} [1080p][HEVC x265 10bit]",
    "[A1B2C3D4E5F60718] 0{}", "Example.Show.2024.01.0{}.Guest.Name.720p", "2024010{}120000123",
    "example-show-disc1-title0{}", "Pilot{}", "TheOneWithTheParty{}", "VTS_01_{}",
    "grp-exampleshow.s01e0{}.720p", "exmpl.10{}.hdtv-grp", "GRP1080pExample10{}x264REPACK",
    "S01E0{}-A1B2C3D4E5F6A7B8", "3f9a1c7be20d4458 Part {}", "00{}_3f9a1c7be20d44588f",
    "NCOP{}", "Example.Show.S01.Part.{}.of.3", "ExampleShow4x0{}DVDRipXviD",
]  # fmt: skip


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


@pytest.mark.parametrize(
    "names", [HASHES, WORDS, LOWER, UUIDS], ids=["hashes", "mixed", "small letters", "identifiers"]
)
def test_bare_videos_under_scrambled_names_say_no_episode(names):
    listed = [*_videos(names), "a.nfo", "sample.mkv"]
    assert names_no_episode(_nzb(*listed))


@pytest.mark.parametrize("style", ORDINARY)
def test_a_name_that_says_anything_is_sent(style):
    assert not names_no_episode(_nzb(*_videos([style.format(n) for n in (1, 2)])))


@pytest.mark.parametrize("par2", ["x.par2", "x.vol03+4.PAR2"])
def test_videos_nzbget_can_give_their_names_back_are_sent(par2):
    assert not names_no_episode(_nzb(*_videos(HASHES), par2))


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


@pytest.mark.parametrize(
    "tag",
    [
        '<file subject="x.par2 yEnc (1/2)">',
        '<file subject="Example.Show.S01E04.mkv yEnc (1/2)">',
        '<file poster="Bob <b@example>" subject="&quot;x.par2&quot; yEnc (1/2)">',
        '<file subject="&quot; &quot; yEnc (1/2)">',
        f'<file subject="&quot;{HASHES[0]}.mkv&quot; &quot;Example.Show.S01E04.mkv&quot;">',
        '<file poster="p">',
        "<file>",
        '<FILE subject="&quot;x.par2&quot; yEnc (1/2)">',
    ],
    ids=[
        "no quotes, par2", "no quotes, named", "a broken poster", "blank", "two names", "no subject", "bare",
        "capitals",
    ],
)  # fmt: skip
def test_a_pack_with_a_file_whose_name_cannot_be_read_is_sent(tag):
    nzb = _nzb(*_videos(HASHES)).replace(b"</nzb>", f"{tag}</file></nzb>".encode())
    assert not names_no_episode(nzb)


def test_a_list_that_cannot_be_read_or_defines_an_entity_is_not_judged():
    assert not names_no_episode(_nzb(*_videos(HASHES))[:-40])
    bomb = _nzb(*_videos(HASHES)).replace(b'nzb.dtd">', b'nzb.dtd" [<!ENTITY a "b">]>')
    assert not names_no_episode(bomb)


@pytest.mark.parametrize("small", ["<a/>", "<a{}/>"], ids=["alike", "each its own"])
def test_reading_the_list_takes_less_memory_than_the_nzb_itself(small):
    many = "".join(small.format(n) for n in range(100_000)).encode()
    nzb = _nzb(*_videos(HASHES)).replace(b"<file", many + b"<file", 1)
    tracemalloc.start()
    try:
        assert names_no_episode(nzb)
        assert tracemalloc.get_traced_memory()[1] < len(nzb)
    finally:
        tracemalloc.stop()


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
