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
import io
import logging
import os
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import IO, cast

from mediaman.domain.library.metadata import ts_audio
from mediaman.domain.library.metadata.ts_audio import TsAudioError

logger = logging.getLogger(__name__)

#: Frames (about a second) of the segment before that go in ahead of a segment.
WARM_UP_FRAMES = 48
#: Segments levelled at once, for everyone together: each ffmpeg may take a whole core.
MAX_AT_ONCE = 2
#: How long a segment waits for its turn, on a thread that requests share, before it stays as it is.
TURN_WAIT_SECONDS = 3.0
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
    #: Given back as it was, its turn not having come.
    waited_out: bool = False


@dataclass(eq=False)
class _Turn:
    """A segment's place in the queue, given up by ``kill``, as an ffmpeg is."""

    changed: threading.Condition
    given_up: bool = False

    def kill(self) -> None:
        with self.changed:
            self.given_up = True
            self.changed.notify_all()


class Leveller:
    """Levels segments with the ffmpeg at *ffmpeg*, an absolute path, few at once."""

    def __init__(self, ffmpeg: str) -> None:
        self._ffmpeg = ffmpeg
        self._changed = threading.Condition()
        # Segments levelled or waiting to be, in order: the first ``MAX_AT_ONCE`` have their turn.
        self._turns: list[_Turn] = []

    def level(
        self,
        segment: bytes,
        warm_up: Sequence[bytes] = (),
        hold: Hold | None = None,
        heard: Callable[[tuple[bytes, ...]], None] | None = None,
    ) -> Levelled:
        """Level *segment*, after the frames *warm_up*; *hold* is given each ffmpeg started,
        and before them the wait for a turn, if there is one: killing it ends the wait.
        *heard* is given the result's ``tail`` before that wait, for a segment after this one.

        A segment whose turn does not come in time is given back as it is.
        Raises :class:`LevelError` for anything short of a segment that plays as the input did.
        """
        try:
            source = ts_audio.parse(segment)
        except TsAudioError as exc:
            raise LevelError("input") from exc
        adts = source.audio
        warm = _matching(warm_up[-WARM_UP_FRAMES:], adts)
        count = len(adts.frames)
        if heard is not None:
            heard(adts.frames[-WARM_UP_FRAMES:])
        with self._turn(hold) as came:
            if not came:
                logger.info("plex_level: too many segments at once; one plays unlevelled")
                return Levelled(segment, adts.frames[-WARM_UP_FRAMES:], waited_out=True)
            data = self._level_segment(segment, source, warm, hold)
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

    @contextlib.contextmanager
    def _turn(self, hold: Hold | None) -> Iterator[bool]:
        """Hold one of the ``MAX_AT_ONCE`` turns; gives ``False`` where it did not come in time."""
        turn = _Turn(self._changed)
        with self._changed:
            self._turns.append(turn)
            waits = turn not in self._turns[:MAX_AT_ONCE]
        try:
            if waits and hold is not None:
                hold(cast("subprocess.Popen[bytes]", turn))
            with self._changed:
                came = self._changed.wait_for(
                    lambda: turn.given_up or turn in self._turns[:MAX_AT_ONCE], TURN_WAIT_SECONDS
                )
                if turn.given_up:
                    raise LevelError("given up")
            yield came
        finally:
            with self._changed:
                self._turns.remove(turn)
                self._changed.notify_all()

    def _level_segment(
        self, segment: bytes, source: ts_audio.Segment, warm: Sequence[bytes], hold: Hold | None
    ) -> bytes:
        adts = source.audio
        count = len(adts.frames)
        levelled = self._level_audio((*warm, *adts.frames), adts, hold)
        # The encoder's output runs one frame behind its input. Kept from here, every frame's
        # transform window lies inside real audio (the last does not reach the encoder's flush),
        # so it joins the next segment's first frame cleanly; the sound plays one frame (about
        # 21 ms) behind its timestamps, the same in every segment.
        start = len(warm)
        cut = levelled[start : start + count]
        if len(cut) != count:
            raise LevelError("audio")
        return self._remux(segment, b"".join(cut), source, hold)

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
        out = io.BytesIO()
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
        # Hands over the buffer itself, so the output is held once.
        return out.getvalue()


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


def _drain(pipe: IO[bytes] | None, out: io.BytesIO, cap: int, over: threading.Event) -> None:
    if pipe is None:
        return
    try:
        while chunk := pipe.read(1 << 16):
            if out.tell() + len(chunk) > cap:
                over.set()
            else:
                out.write(chunk)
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
