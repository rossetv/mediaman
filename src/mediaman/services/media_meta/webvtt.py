"""Text subtitles as WebVTT, which a browser draws over the picture itself.

Reads SubRip, WebVTT and ASS/SSA. Of the styling only italics, bold and underline are kept;
positions, colours and fonts are dropped, so each cue is plain text.
"""

from __future__ import annotations

import re

_TIME = r"(?:(\d{1,2}):)?(\d{1,2}):(\d{1,2})(?:[.,](\d{1,3}))?"
_TIMING_RE = re.compile(rf"^\s*{_TIME}\s*-->\s*{_TIME}")
_ASS_TIME_RE = re.compile(rf"^\s*{_TIME}\s*$")
_KEPT_TAG_RE = re.compile(r"</?[ibu]\s*>", re.IGNORECASE)
_ESCAPED_KEPT_RE = re.compile(r"&lt;(/?)([ibu])\s*&gt;", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]*>")
_OVERRIDE_RE = re.compile(r"\{[^}]*\}")


def _kept_tag(match: re.Match[str]) -> str:
    return match[0] if _KEPT_TAG_RE.fullmatch(match[0]) else ""


def _ms(hours: str | None, minutes: str, seconds: str, fraction: str | None) -> int:
    # Hundredths in ASS, thousandths elsewhere: either way the digits are a fraction.
    millis = int((fraction or "0").ljust(3, "0"))
    return ((int(hours or 0) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + millis


def _stamp(ms: int) -> str:
    seconds, millis = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{millis:03}"


def _cue_text(lines: list[str]) -> str:
    """The cue's lines as WebVTT cue text: nothing in it is read as markup but i, b and u."""
    out = []
    for line in lines:
        line = _TAG_RE.sub(_kept_tag, _OVERRIDE_RE.sub("", line))
        line = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        line = _ESCAPED_KEPT_RE.sub(lambda m: f"<{m[1]}{m[2].lower()}>", line).strip()
        if line:
            out.append(line)
    return "\n".join(out)


def _blocks(text: str) -> list[tuple[int, int, str]]:
    """The cues of SubRip or WebVTT: each block with a timing line, the text below it."""
    cues = []
    for block in re.split(r"\n\s*\n", text):
        lines = block.split("\n")
        for i, line in enumerate(lines):
            timing = _TIMING_RE.match(line)
            if timing:
                times = timing.groups()
                cues.append((_ms(*times[:4]), _ms(*times[4:]), _cue_text(lines[i + 1 :])))
                break
    return cues


def _ass(text: str) -> list[tuple[int, int, str]]:
    """The dialogue of an ASS or SSA script."""
    fields: list[str] = []
    cues = []
    section = ""
    for line in text.split("\n"):
        line = line.strip()
        if line.startswith("["):
            section = line.lower()
        elif section == "[events]" and line.lower().startswith("format:"):
            fields = [f.strip().lower() for f in line[7:].split(",")]
        elif section == "[events]" and line.lower().startswith("dialogue:") and fields:
            values = line[9:].split(",", len(fields) - 1)
            if len(values) != len(fields) or "text" not in fields:
                continue
            row = dict(zip(fields, values, strict=True))
            start = _ASS_TIME_RE.match(row.get("start", ""))
            end = _ASS_TIME_RE.match(row.get("end", ""))
            if start is None or end is None:
                continue
            words = re.sub(r"\\[Nn]", "\n", row["text"]).replace("\\h", " ")
            cues.append((_ms(*start.groups()), _ms(*end.groups()), _cue_text(words.split("\n"))))
    return sorted(cues, key=lambda cue: cue[0])


def _decode(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Older SubRip files are often in the Windows code page rather than UTF-8.
        text = raw.decode("cp1252", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def to_webvtt(raw: bytes, starts: tuple[float, float] | None = None) -> str:
    """*raw* subtitles in SubRip, WebVTT or ASS/SSA as a WebVTT file; one with no cues where
    nothing in it can be read. With *starts*, ``(from_s, until_s)``, only the cues that start
    from the one and before the other."""
    text = _decode(raw)
    cues = _ass(text) if re.search(r"^\s*\[events\]", text, re.I | re.M) else _blocks(text)
    low, high = (0, None) if starts is None else (starts[0] * 1000, starts[1] * 1000)
    body = "".join(
        f"{_stamp(start)} --> {_stamp(end)}\n{words}\n\n"
        for start, end, words in cues
        if words and end > start and low <= start and (high is None or start < high)
    )
    return "WEBVTT\n\n" + body
