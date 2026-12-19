"""Make the loud parts of one TS segment's audio quieter with ffmpeg, keeping all else as it was.

Each segment is levelled on its own, so any segment of a stream can be asked for in any order.
Two ffmpeg runs per segment: the first levels the audio (the end of the segment before, if
given, goes in first so the compressor and the AAC encoder start warm and the join does not
click); the second puts the levelled audio back beside the untouched video, with the same
PIDs and timestamps. The output is parsed again and must hold the same frames at the same
times, or the segment is not levelled.

ffmpeg reads and writes pipes only: fixed arguments, no shell, explicit input formats, the pipe
protocol alone, never a URL or a path. Its error output is thrown away unread.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import subprocess
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import IO

from mediaman.domain.library.metadata import ts_audio
from mediaman.domain.library.metadata.ts_audio import TsAudioError

logger = logging.getLogger(__name__)

#: Frames (about a second) of the segment before that go in ahead of a segment.
WARM_UP_FRAMES = 48
_LEVEL_TIMEOUT = 5.0
_REMUX_TIMEOUT = 10.0
# The image installs its own ffmpeg in /usr/local/bin.
_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin"}
#: Speech-level sound (-30 dBFS) stays within a fraction of a dB; a scene 16 dB louder comes
#: out about 8 dB quieter.
_COMPRESSOR = (
    "acompressor=threshold=0.063:ratio=3:attack=5:release=250:knee=2.8:makeup=1:link=maximum,"
    "alimiter=limit=0.97:level=disabled:latency=1"
)
_HEAD = ["-hide_banner", "-nostats", "-loglevel", "error", "-threads", "1", "-timelimit", "20"]

Hold = Callable[["subprocess.Popen[bytes]"], None]


class LevelError(Exception):
    """A segment could not be levelled; *kind* says how, *code* is ffmpeg's exit status."""

    def __init__(self, kind: str, code: int | None = None) -> None:
        super().__init__(kind if code is None else f"{kind} (exit {code})")
        self.kind = kind
        self.code = code


@dataclass(frozen=True)
class Levelled:
    data: bytes
    #: The segment's last input frames, the warm-up for the segment after it.
    tail: tuple[bytes, ...]


class Leveller:
    """Levels segments with the ffmpeg at *ffmpeg*, an absolute path."""

    def __init__(self, ffmpeg: str) -> None:
        self._ffmpeg = ffmpeg

    def level(
        self, segment: bytes, warm_up: Sequence[bytes] = (), hold: Hold | None = None
    ) -> Levelled:
        """Level *segment*, after the frames *warm_up*; *hold* is given each ffmpeg started.

        Raises :class:`LevelError` for anything short of a segment that plays as the input did.
        """
        try:
            source = ts_audio.parse(segment)
        except TsAudioError as exc:
            raise LevelError("input") from exc
        adts = source.audio
        warm = _matching(warm_up[-WARM_UP_FRAMES:], adts)
        count = len(adts.frames)
        levelled = self._level_audio(warm + adts.frames, adts, hold)
        # The encoder's output runs one frame behind its input. Kept from here, every frame's
        # transform window lies inside real audio (the last does not reach the encoder's flush),
        # so it joins the next segment's first frame cleanly; the sound plays one frame (about
        # 21 ms) behind its timestamps, the same in every segment.
        start = len(warm)
        cut = levelled[start : start + count]
        if len(cut) != count:
            raise LevelError("audio")
        data = self._remux(segment, b"".join(cut), source, hold)
        try:
            out = ts_audio.parse(data)
        except TsAudioError as exc:
            raise LevelError("output") from exc
        same_start = abs(out.first_pts - source.first_pts) <= 1
        if (
            (out.pmt_pid, out.video_pid, out.audio_pid)
            != (source.pmt_pid, source.video_pid, source.audio_pid)
            or not same_start
            or len(out.audio.frames) != count
            or out.video_pts != source.video_pts
        ):
            raise LevelError("output")
        return Levelled(data, adts.frames[-WARM_UP_FRAMES:])

    def _level_audio(
        self, frames: Sequence[bytes], adts: ts_audio.Adts, hold: Hold | None
    ) -> tuple[bytes, ...]:
        args = [
            *_HEAD,
            "-protocol_whitelist", "pipe",
            "-f", "aac", "-i", "pipe:0",
            "-map", "0:a:0",
            "-af", _COMPRESSOR,
            "-c:a", "aac", "-aac_pns", "0", "-b:a", "192k",
            "-ar", str(adts.sample_rate), "-ac", str(adts.channels),
            "-flags:a", "+bitexact", "-fflags", "+bitexact",
            "-f", "adts", "pipe:1",
        ]  # fmt: skip
        out = self._run(args, b"".join(frames), None, _LEVEL_TIMEOUT, hold)
        try:
            levelled = ts_audio.parse_adts(out)
        except TsAudioError as exc:
            raise LevelError("audio") from exc
        if (levelled.sample_rate, levelled.channels) != (adts.sample_rate, adts.channels):
            raise LevelError("audio")
        return levelled.frames

    def _remux(
        self, segment: bytes, audio: bytes, source: ts_audio.Segment, hold: Hold | None
    ) -> bytes:
        read_end, write_end = os.pipe()
        args = [
            *_HEAD,
            "-protocol_whitelist", "pipe",
            "-f", "mpegts", "-i", "pipe:0",
            "-protocol_whitelist", "pipe",
            "-itsoffset", f"{source.first_pts / ts_audio.CLOCK:.6f}",
            "-f", "aac", "-i", f"pipe:{read_end}",
            "-map", "0:v:0", "-c:v", "copy",
            "-map", "1:a:0", "-c:a", "copy",
            "-copyts", "-mpegts_copyts", "1",
            "-mpegts_pmt_start_pid", str(source.pmt_pid),
            "-streamid", f"0:{source.video_pid}",
            "-streamid", f"1:{source.audio_pid}",
            "-fflags", "+bitexact",
            "-f", "mpegts", "pipe:1",
        ]  # fmt: skip
        return self._run(args, segment, (read_end, write_end, audio), _REMUX_TIMEOUT, hold)

    def _run(
        self,
        args: list[str],
        stdin: bytes,
        extra: tuple[int, int, bytes] | None,
        timeout: float,
        hold: Hold | None,
    ) -> bytes:
        """Run ffmpeg on *stdin* and give back its output.

        *extra* is a pipe's two ends and the bytes for it; the child reads the first, and both
        are closed here whatever happens.
        """
        cap = 4 * (len(stdin) + (len(extra[2]) if extra else 0)) + (1 << 20)
        try:
            proc = subprocess.Popen(
                [self._ffmpeg, *args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                pass_fds=(extra[0],) if extra else (),
                env=_ENV,
                shell=False,
            )
        except OSError as exc:
            if extra:
                os.close(extra[0])
                os.close(extra[1])
            raise LevelError("start") from exc
        pipes: list[IO[bytes]] = [p for p in (proc.stdin, proc.stdout) if p is not None]
        out = bytearray()
        over = threading.Event()
        threads = [
            threading.Thread(target=_feed, args=(proc.stdin, stdin), daemon=True),
            threading.Thread(target=_drain, args=(proc.stdout, out, cap, over), daemon=True),
        ]
        if extra:
            os.close(extra[0])
            pipes.append(os.fdopen(extra[1], "wb"))
            threads.append(threading.Thread(target=_feed, args=(pipes[-1], extra[2]), daemon=True))
        try:
            if hold is not None:
                hold(proc)
            for thread in threads:
                thread.start()
            try:
                code = proc.wait(timeout)
            except subprocess.TimeoutExpired as exc:
                raise LevelError("timeout") from exc
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for thread in threads:
                if thread.ident is not None:
                    thread.join()
            for pipe in pipes:
                _close(pipe)
        if code != 0:
            raise LevelError("exit", code)
        if over.is_set():
            raise LevelError("output")
        return bytes(out)


def tail_of(segment: bytes) -> tuple[bytes, ...]:
    """The last input frames of *segment* as it is, the warm-up for the segment after it; none
    where it cannot be read."""
    try:
        return ts_audio.parse(segment).audio.frames[-WARM_UP_FRAMES:]
    except TsAudioError:
        return ()


def _matching(frames: Sequence[bytes], adts: ts_audio.Adts) -> tuple[bytes, ...]:
    """*frames*, if they are whole ADTS frames of *adts*'s format; else none."""
    if not frames:
        return ()
    try:
        warm = ts_audio.parse_adts(b"".join(frames))
    except TsAudioError:
        return ()
    if (warm.sample_rate, warm.channels) != (adts.sample_rate, adts.channels):
        return ()
    return warm.frames


def _feed(pipe: IO[bytes] | None, data: bytes) -> None:
    if pipe is None:
        return
    with contextlib.suppress(ValueError, OSError):
        pipe.write(data)
    _close(pipe)


def _close(pipe: IO[bytes]) -> None:
    with contextlib.suppress(OSError):
        pipe.close()


def _drain(pipe: IO[bytes] | None, out: bytearray, cap: int, over: threading.Event) -> None:
    if pipe is None:
        return
    try:
        while chunk := pipe.read(1 << 16):
            if len(out) + len(chunk) > cap:
                over.set()
            else:
                out += chunk
    except (ValueError, OSError):
        pass


def find_leveller() -> Leveller | None:
    """The leveller for this machine's ffmpeg, or ``None`` (and a warning) if it has none."""
    path = shutil.which("ffmpeg", path=_ENV["PATH"])
    if path is not None:
        try:
            done = subprocess.run(
                [path, "-hide_banner", "-version"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=_ENV,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            done = None
        if done is not None and done.returncode == 0:
            return Leveller(path)
    logger.warning("ffmpeg not found or not working; Reduce loud sounds is unavailable")
    return None
