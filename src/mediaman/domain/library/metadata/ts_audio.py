"""Read the audio of one HLS segment in MPEG-TS: its PIDs, first PTS and ADTS frames.

Pure parsing, no I/O. A segment is taken only in the shape Plex's transcoder writes: one
program, one video stream and one AAC stream in ADTS, every audio frame one AAC block, the
frames back to back from the first PES on. Anything else raises :class:`TsAudioError`, so a
caller never rewrites a segment it has not understood.
"""

from __future__ import annotations

import struct
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

PACKET = 188
#: A packet's sync byte, flags and PID, control byte, and the length of its adaptation field.
_HEADER = struct.Struct(">BHBB183x")
#: PTS ticks per second.
CLOCK = 90_000
#: Samples in one AAC frame.
FRAME_SAMPLES = 1024
_PTS_WRAP = 1 << 33
#: As long as a PES header gets; no more of a picture is read than this.
_PES_HEADER_MAX = 9 + 255

_ADTS_AAC = 0x0F
_VIDEO_TYPES = frozenset({0x01, 0x02, 0x10, 0x1B, 0x24})
#: MPEG audio, AAC in ADTS and LATM, AC-3 and E-AC-3.
_AUDIO_TYPES = frozenset({0x03, 0x04, _ADTS_AAC, 0x11, 0x81, 0x87})
_SAMPLE_RATES = (
    96000,
    88200,
    64000,
    48000,
    44100,
    32000,
    24000,
    22050,
    16000,
    12000,
    11025,
    8000,
    7350,
)


class TsAudioError(ValueError):
    """The bytes are not a segment of the shape this module reads."""


@dataclass(frozen=True)
class Adts:
    """ADTS frames, whole and in order, all of one format."""

    frames: tuple[bytes, ...]
    sample_rate: int
    channels: int


@dataclass(frozen=True)
class Segment:
    """What a TS segment holds, as far as levelling its audio needs."""

    pmt_pid: int
    video_pid: int
    audio_pid: int
    #: PTS of the first audio frame, in 90 kHz ticks.
    first_pts: int
    audio: Adts
    #: PTS of each video PES, in order (``None`` where one has none).
    video_pts: tuple[int | None, ...]


def frame_pts(first_pts: int, index: int, sample_rate: int) -> int:
    """PTS of audio frame *index* of a run that starts at *first_pts*."""
    return (first_pts + round(index * FRAME_SAMPLES * CLOCK / sample_rate)) % _PTS_WRAP


def parse_adts(data: bytes) -> Adts:
    """Split *data* into ADTS frames; it must end on a frame's end."""
    frames: list[bytes] = []
    fmt: tuple[int, int] | None = None
    pos = 0
    while pos < len(data):
        rate, channels, length = _adts_header(data, pos)
        if fmt is None:
            fmt = (rate, channels)
        elif fmt != (rate, channels):
            raise TsAudioError("audio format changes between frames")
        frames.append(data[pos : pos + length])
        pos += length
    if fmt is None:
        raise TsAudioError("no audio frames")
    return Adts(tuple(frames), fmt[0], fmt[1])


def _adts_header(data: bytes, pos: int) -> tuple[int, int, int]:
    if len(data) - pos < 7:
        raise TsAudioError("audio frame cut short")
    head = data[pos : pos + 7]
    if head[0] != 0xFF or head[1] & 0xF6 != 0xF0:
        raise TsAudioError("audio frame has no ADTS header")
    rate_index = (head[2] >> 2) & 0x0F
    channels = ((head[2] & 0x01) << 2) | (head[3] >> 6)
    length = ((head[3] & 0x03) << 11) | (head[4] << 3) | (head[5] >> 5)
    header_len = 7 if head[1] & 0x01 else 9
    if rate_index >= len(_SAMPLE_RATES) or channels == 0:
        raise TsAudioError("audio format not supported")
    if head[6] & 0x03:
        raise TsAudioError("audio frame holds more than one block")
    if length <= header_len or pos + length > len(data):
        raise TsAudioError("audio frame cut short")
    return _SAMPLE_RATES[rate_index], channels, length


def parse(data: bytes) -> Segment:
    """Read *data*, one whole TS segment."""
    if not data or len(data) % PACKET:
        raise TsAudioError("not whole TS packets")
    pmt_pid = _program_map_pid(_packets(data))
    video_pid, audio_pid = _streams(_packets(data), pmt_pid)
    video_pts, audio = _units(data, video_pid, audio_pid)
    first_pts, adts = _audio(_pes(audio))
    return Segment(
        pmt_pid=pmt_pid,
        video_pid=video_pid,
        audio_pid=audio_pid,
        first_pts=first_pts,
        audio=adts,
        video_pts=video_pts,
    )


def _packets(data: bytes) -> Iterator[tuple[int, bool, bytes]]:
    # Read one at a time: a segment holds too many packets to keep an object for each.
    return (_payload(data, at) for at in range(0, len(data), PACKET))


def _payload(data: bytes, at: int) -> tuple[int, bool, bytes]:
    """(PID, starts a unit, payload) of the packet at *at*."""
    pid, start, begins = _place(data, at)
    return pid, start, data[begins : at + PACKET]


def _place(data: bytes, at: int) -> tuple[int, bool, int]:
    """(PID, starts a unit, where its payload begins) of the packet at *at*; one without a
    payload begins at its end."""
    if data[at] != 0x47:
        raise TsAudioError("lost TS sync")
    if data[at + 1] & 0x80:
        raise TsAudioError("TS packet marked as damaged")
    pid = ((data[at + 1] & 0x1F) << 8) | data[at + 2]
    start = bool(data[at + 1] & 0x40)
    control = (data[at + 3] >> 4) & 0x03
    if control == 0:
        raise TsAudioError("TS packet has a reserved field set")
    offset = 4
    if control & 0x02:
        offset += 1 + data[at + 4]
        if offset > PACKET:
            raise TsAudioError("TS adaptation field too long")
    return pid, start, at + (offset if control & 0x01 else PACKET)


def _section(packets: Iterable[tuple[int, bool, bytes]], pid: int, table_id: int) -> bytes:
    """Body of the first table *table_id* on *pid*, after its 8-byte header, before its CRC."""
    for packet_pid, start, payload in packets:
        if packet_pid != pid or not start or not payload:
            continue
        section = payload[1 + payload[0] :]
        if len(section) < 3 or section[0] != table_id:
            raise TsAudioError("unexpected table")
        length = ((section[1] & 0x0F) << 8) | section[2]
        if length < 9 or 3 + length > len(section):
            raise TsAudioError("table cut short")
        return section[8 : 3 + length - 4]
    raise TsAudioError("table missing")


def _program_map_pid(packets: Iterable[tuple[int, bool, bytes]]) -> int:
    body = _section(packets, 0x0000, 0x00)
    pids = [
        ((body[i + 2] & 0x1F) << 8) | body[i + 3]
        for i in range(0, len(body) - 3, 4)
        if (body[i] << 8) | body[i + 1]
    ]
    if len(pids) != 1:
        raise TsAudioError("not one program")
    return pids[0]


def no_picture(head: bytes) -> bool:
    """Whether *head*, the first bytes of a TS segment, holds no picture for sure: its packets
    carry no PAT, or its program map names only sound. Bytes it cannot read, and a stream of a
    kind it does not know, are taken to hold one."""
    whole = len(head) - len(head) % PACKET
    try:
        packets = [_payload(head, at) for at in range(0, whole, PACKET)]
        if not packets:
            return False
        if not any(pid == 0x0000 and start for pid, start, _ in packets):
            return True
        kinds = _kinds(packets, _program_map_pid(packets))
    except TsAudioError:
        return False
    return bool(kinds) and all(kind in _AUDIO_TYPES for kind, _ in kinds)


def _streams(packets: Iterable[tuple[int, bool, bytes]], pmt_pid: int) -> tuple[int, int]:
    video: list[int] = []
    audio: list[int] = []
    for kind, pid in _kinds(packets, pmt_pid):
        if kind == _ADTS_AAC:
            audio.append(pid)
        elif kind in _VIDEO_TYPES:
            video.append(pid)
        else:
            raise TsAudioError("stream of a kind not handled")
    if len(video) != 1 or len(audio) != 1:
        raise TsAudioError("not one video and one AAC stream")
    return video[0], audio[0]


def _kinds(packets: Iterable[tuple[int, bool, bytes]], pmt_pid: int) -> list[tuple[int, int]]:
    """(stream type, PID) of each stream the program map names."""
    body = _section(packets, pmt_pid, 0x02)
    if len(body) < 4:
        raise TsAudioError("table cut short")
    pos = 4 + (((body[2] & 0x0F) << 8) | body[3])
    kinds: list[tuple[int, int]] = []
    while pos + 5 <= len(body):
        kinds.append((body[pos], ((body[pos + 1] & 0x1F) << 8) | body[pos + 2]))
        pos += 5 + (((body[pos + 3] & 0x0F) << 8) | body[pos + 4])
    return kinds


def _units(
    data: bytes, video_pid: int, audio_pid: int
) -> tuple[tuple[int | None, ...], list[bytearray]]:
    """The PTS of each PES of the picture, and the PES of the sound. A damaged packet is refused
    on any PID."""
    video: list[bytearray] = []
    audio: list[bytearray] = []
    in_header = True
    # Most packets are the inside of a picture: they cost no call and no copy.
    for index, (sync, flags, control, filled) in enumerate(_HEADER.iter_unpack(data)):
        if (
            sync != 0x47
            or flags & 0x8000
            or not control & 0x30
            or (control & 0x20 and filled > PACKET - 5)
        ):
            _place(data, index * PACKET)  # raises, saying which
        pid = flags & 0x1FFF
        if pid == video_pid and (in_header or flags & 0x4000):
            _add(video, data, index * PACKET)
            in_header = len(video[-1]) < _PES_HEADER_MAX
        if pid == audio_pid:
            _add(audio, data, index * PACKET)
    return tuple(pts for pts, _ in _pes(video)), audio


def _add(units: list[bytearray], data: bytes, at: int) -> None:
    """Add the packet at *at* to *units*, the PES of its PID so far."""
    _, start, payload = _payload(data, at)
    if start:
        units.append(bytearray(payload))
    elif units:
        units[-1] += payload
    else:
        raise TsAudioError("stream starts inside a packet")


def _pes(units: list[bytearray]) -> list[tuple[int | None, bytearray]]:
    """(PTS, elementary bytes) of each PES of *units*, whose headers are taken off in place."""
    out: list[tuple[int | None, bytearray]] = []
    for unit in units:
        if len(unit) < 9 or unit[:3] != b"\x00\x00\x01":
            raise TsAudioError("PES header missing")
        body = 9 + unit[8]
        if body > len(unit):
            raise TsAudioError("PES header cut short")
        pts = _pts(unit[9:14]) if unit[7] & 0x80 else None
        del unit[:body]
        out.append((pts, unit))
    if not out:
        raise TsAudioError("stream has no data")
    return out


def _pts(field: bytearray) -> int:
    if len(field) < 5:
        raise TsAudioError("PTS cut short")
    return (
        ((field[0] >> 1) & 0x07) << 30
        | field[1] << 22
        | (field[2] >> 1) << 15
        | field[3] << 7
        | field[4] >> 1
    )


def _audio(units: list[tuple[int | None, bytearray]]) -> tuple[int, Adts]:
    """First PTS and frames of the audio PES, checked to run on without a gap."""
    first_pts = units[0][0]
    if first_pts is None:
        raise TsAudioError("first audio PES has no PTS")
    adts = parse_adts(b"".join(es for _, es in units))
    starts: dict[int, int] = {}
    offset = 0
    for index, frame in enumerate(adts.frames):
        starts[offset] = index
        offset += len(frame)
    offset = 0
    for pts, es in units:
        if pts is not None:
            if offset not in starts:
                raise TsAudioError("audio PES starts inside a frame")
            expected = frame_pts(first_pts, starts[offset], adts.sample_rate)
            if min((pts - expected) % _PTS_WRAP, (expected - pts) % _PTS_WRAP) > 1:
                raise TsAudioError("audio frames are not contiguous")
        offset += len(es)
    return first_pts, adts
