"""Reading a TS segment's audio: PIDs, first PTS and ADTS frames, and what is refused."""

from __future__ import annotations

import tracemalloc

import pytest

from mediaman.domain.library.metadata import ts_audio
from mediaman.domain.library.metadata.ts_audio import TsAudioError

VIDEO_PID = 0x100
AUDIO_PID = 0x101
PMT_PID = 0x1000
TICKS_48K = 1920


def adts_frame(body: bytes = b"\x21\x10", *, rate_index: int = 3, channels: int = 2) -> bytes:
    """One ADTS frame (no CRC) around *body*."""
    length = 7 + len(body)
    return (
        bytes(
            [
                0xFF,
                0xF1,
                (1 << 6) | (rate_index << 2) | (channels >> 2),
                ((channels & 3) << 6) | (length >> 11),
                (length >> 3) & 0xFF,
                ((length & 7) << 5) | 0x1F,
                0xFC,
            ]
        )
        + body
    )


def _pts_field(pts: int) -> bytes:
    return bytes(
        [
            0x21 | ((pts >> 29) & 0x0E),
            (pts >> 22) & 0xFF,
            ((pts >> 14) & 0xFE) | 1,
            (pts >> 7) & 0xFF,
            ((pts << 1) & 0xFE) | 1,
        ]
    )


def pes(stream_id: int, pts: int | None, es: bytes) -> bytes:
    header = _pts_field(pts) if pts is not None else b""
    flags = 0x80 if pts is not None else 0
    size = 3 + len(header) + len(es)
    length = size if stream_id != 0xE0 else 0
    return (
        b"\x00\x00\x01"
        + bytes([stream_id, length >> 8, length & 0xFF, 0x80, flags, len(header)])
        + header
        + es
    )


def packets(pid: int, unit: bytes) -> bytes:
    """*unit* (a PES) cut into TS packets, the last padded with adaptation stuffing."""
    out = bytearray()
    first = True
    pos = 0
    while pos < len(unit):
        chunk = unit[pos : pos + 184]
        pos += len(chunk)
        head = bytes([0x47, (0x40 if first else 0) | (pid >> 8), pid & 0xFF])
        first = False
        if len(chunk) == 184:
            out += head + b"\x10" + chunk
        elif len(chunk) == 183:
            out += head + b"\x30\x00" + chunk
        else:
            fill = 183 - len(chunk)
            out += head + b"\x30" + bytes([fill, 0]) + b"\xff" * (fill - 1) + chunk
    return bytes(out)


def _psi(pid: int, table_id: int, body: bytes) -> bytes:
    length = 5 + len(body) + 4
    section = (
        bytes([table_id, 0xB0 | (length >> 8), length & 0xFF, 0, 1, 0xC1, 0, 0])
        + body
        + b"\x00" * 4
    )
    payload = b"\x00" + section
    return bytes([0x47, 0x40 | (pid >> 8), pid & 0xFF, 0x10]) + payload.ljust(184, b"\xff")


def segment(
    audio: list[tuple[int | None, list[bytes]]],
    *,
    video_pts: tuple[int | None, ...] = (126000, 129750),
    streams: tuple[tuple[int, int], ...] = ((0x1B, VIDEO_PID), (0x0F, AUDIO_PID)),
    pmt_pid: int = PMT_PID,
) -> bytes:
    """A TS segment: PAT, PMT, then video and audio PES in turn."""
    pat = _psi(0, 0x00, bytes([0, 1, 0xE0 | (pmt_pid >> 8), pmt_pid & 0xFF]))
    es_loop = b"".join(
        bytes([kind, 0xE0 | (pid >> 8), pid & 0xFF, 0xF0, 0]) for kind, pid in streams
    )
    pmt = _psi(pmt_pid, 0x02, bytes([0xE0 | (VIDEO_PID >> 8), VIDEO_PID & 0xFF, 0xF0, 0]) + es_loop)
    out = bytearray(pat + pmt)
    for index in range(max(len(video_pts), len(audio))):
        if index < len(video_pts):
            out += packets(VIDEO_PID, pes(0xE0, video_pts[index], b"\x00\x00\x00\x01\x09\xf0" * 40))
        if index < len(audio):
            pts, frames = audio[index]
            out += packets(AUDIO_PID, pes(0xC0, pts, b"".join(frames)))
    return bytes(out)


def frames(count: int, start: int = 0) -> list[bytes]:
    return [adts_frame(bytes([0x21, i % 256]) * (1 + i % 3)) for i in range(start, start + count)]


def test_reads_pids_first_pts_frames_and_format():
    first, second = frames(3), frames(2, 3)
    data = segment([(126000, first), (126000 + 3 * TICKS_48K, second)])

    seg = ts_audio.parse(data)

    assert (seg.pmt_pid, seg.video_pid, seg.audio_pid) == (PMT_PID, VIDEO_PID, AUDIO_PID)
    assert seg.first_pts == 126000
    assert seg.audio.frames == tuple(first + second)
    assert (seg.audio.sample_rate, seg.audio.channels) == (48000, 2)
    assert seg.video_pts == (126000, 129750)


def test_frames_running_through_the_pts_wrap_are_contiguous():
    start = (1 << 33) - TICKS_48K
    # a tick early, as a muxer's rounding may put it, on the far side of the wrap
    data = segment([(start, frames(1)), ((1 << 33) - 1, frames(2, 1))])

    assert ts_audio.parse(data).first_pts == start


def _rejected_segments() -> dict[str, bytes]:
    good = segment([(126000, frames(3)), (126000 + 3 * TICKS_48K, frames(2, 3))])
    return {
        "a gap between audio PES": segment(
            [(126000, frames(3)), (126000 + 4 * TICKS_48K, frames(2))]
        ),
        "no audio stream": segment([], streams=((0x1B, VIDEO_PID),)),
        "AC-3 instead of AAC": segment(
            [(0, frames(2))], streams=((0x1B, VIDEO_PID), (0x81, AUDIO_PID))
        ),
        "a data stream beside them": segment(
            [(0, frames(2))], streams=((0x1B, VIDEO_PID), (0x0F, AUDIO_PID), (0x15, 0x102))
        ),
        "two audio streams": segment(
            [(0, frames(2))], streams=((0x1B, VIDEO_PID), (0x0F, AUDIO_PID), (0x0F, 0x102))
        ),
        "a cut-off packet": good[:-10],
        "lost sync": good[:376] + b"\x00" + good[377:],
        "an audio frame cut short": segment([(0, [adts_frame()[:-1]])]),
        "audio format changing": segment([(0, [adts_frame(), adts_frame(rate_index=4)])]),
        "first audio PES without PTS": segment([(None, frames(2))]),
        "empty": b"",
    }


@pytest.mark.parametrize("data", _rejected_segments().values(), ids=_rejected_segments().keys())
def test_refuses_what_it_does_not_understand(data):
    with pytest.raises(TsAudioError):
        ts_audio.parse(data)


def _lone_packet(pid: int) -> bytes:
    return bytes([0x47, 0x40 | (pid >> 8), pid & 0xFF, 0x10]).ljust(ts_audio.PACKET, b"\xff")


@pytest.mark.parametrize(
    "head",
    [
        _lone_packet(AUDIO_PID),
        segment([(0, frames(2))], streams=((0x0F, AUDIO_PID),), video_pts=()),
    ],
    ids=["a packet with no PAT", "a program map with no video stream"],
)
def test_a_segment_past_the_end_of_the_picture_holds_none(head):
    assert ts_audio.no_picture(head)


def _with_pictures() -> dict[str, bytes]:
    good = segment([(126000, frames(3))])
    return {
        "a whole segment": good,
        "only its start": good[: 2 * ts_audio.PACKET + 50],
        "AC-3 beside the video": segment(
            [(0, frames(2))], streams=((0x1B, VIDEO_PID), (0x81, AUDIO_PID))
        ),
        "a video stream of a kind not known": segment(
            [(0, frames(2))], streams=((0xEA, VIDEO_PID), (0x0F, AUDIO_PID))
        ),
        "lost sync": b"\x00" + good[1:],
        "less than a packet": good[:100],
    }


@pytest.mark.parametrize("head", _with_pictures().values(), ids=_with_pictures().keys())
def test_a_segment_with_a_picture_or_not_understood_is_not_taken_to_hold_none(head):
    assert not ts_audio.no_picture(head)


def _thin(pid: int, unit: bytes, size: int) -> bytes:
    """*unit* in TS packets of *size* payload bytes each, the rest adaptation stuffing."""
    out = bytearray()
    for pos in range(0, len(unit), size):
        chunk = unit[pos : pos + size]
        fill = 183 - len(chunk)
        head = bytes([0x47, (0x40 if pos == 0 else 0) | (pid >> 8), pid & 0xFF, 0x30])
        out += head + bytes([fill, 0]) + b"\xff" * (fill - 1) + chunk
    return bytes(out)


def _tables_and_sound() -> tuple[bytes, bytes]:
    data = segment([(126000, frames(3))], video_pts=())
    return data[: 2 * ts_audio.PACKET], data[2 * ts_audio.PACKET :]


@pytest.mark.parametrize("size", [1, 6, 11])
def test_a_picture_header_spread_over_packets_is_read_whole(size):
    tables, sound = _tables_and_sound()
    pictures = b"".join(
        _thin(VIDEO_PID, pes(0xE0, pts, b"\x09" * 600), size) for pts in (126000, 129750)
    )

    seg = ts_audio.parse(tables + pictures + sound)

    assert seg.video_pts == (126000, 129750)
    assert seg.audio.frames == tuple(frames(3))


@pytest.mark.parametrize(
    ("picture", "said"),
    [
        (b"\x00\x00\x02" + pes(0xE0, 0, b"\x09" * 600)[3:], "PES header missing"),
        (pes(0xE0, 0, b"")[:8] + b"\xff" + b"\x09" * 100, "PES header cut short"),
    ],
    ids=["no start code", "a header longer than the picture"],
)
def test_a_picture_with_a_broken_header_is_refused(picture, said):
    tables, sound = _tables_and_sound()

    with pytest.raises(TsAudioError, match=said):
        ts_audio.parse(tables + packets(VIDEO_PID, picture) + sound)


def test_a_damaged_packet_deep_inside_a_picture_is_refused():
    tables, sound = _tables_and_sound()
    picture = bytearray(packets(VIDEO_PID, pes(0xE0, 0, b"\x09" * 4000)))
    picture[10 * ts_audio.PACKET + 1] |= 0x80

    with pytest.raises(TsAudioError, match="damaged"):
        ts_audio.parse(tables + bytes(picture) + sound)


@pytest.mark.parametrize(
    ("at", "byte", "said"),
    [(0, 0x46, "sync"), (1, 0x80, "damaged"), (3, 0x00, "reserved"), (4, 184, "too long")],
    ids=["no sync byte", "marked as damaged", "reserved control", "adaptation field too long"],
)
def test_a_damaged_packet_that_nothing_reads_is_refused(at, byte, said):
    tables, sound = _tables_and_sound()
    picture = packets(VIDEO_PID, pes(0xE0, 0, b"\x09" * 100))
    stray = bytearray(b"\x47\x1f\xff\x30\xb7" + b"\xff" * 183)
    assert ts_audio.parse(tables + picture + bytes(stray) + sound).video_pts == (0,)
    stray[at] = byte

    with pytest.raises(TsAudioError, match=said):
        ts_audio.parse(tables + picture + bytes(stray) + sound)


def test_sound_and_picture_on_one_pid_are_both_read():
    data = segment(
        [(126000, frames(3))], video_pts=(), streams=((0x1B, AUDIO_PID), (0x0F, AUDIO_PID))
    )

    seg = ts_audio.parse(data)

    assert (seg.video_pts, seg.audio.frames) == ((126000,), tuple(frames(3)))


def test_reading_a_segment_holds_far_less_than_the_segment_beside_it():
    tables, sound = _tables_and_sound()
    data = tables + packets(VIDEO_PID, pes(0xE0, 126000, b"\x09" * 2_000_000)) + sound

    tracemalloc.start()
    try:
        ts_audio.parse(data)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert peak < len(data) / 4
