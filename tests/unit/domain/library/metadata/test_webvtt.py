"""Tests for turning text subtitles into WebVTT."""

from __future__ import annotations

from mediaman.domain.library.metadata.webvtt import to_webvtt


def _cues(vtt: str) -> list[list[str]]:
    assert vtt.startswith("WEBVTT\n\n")
    return [block.split("\n") for block in vtt[8:].strip().split("\n\n") if block]


def test_subrip_timing_becomes_webvtt_timing_to_the_millisecond():
    srt = (
        "﻿1\r\n00:00:02,499 --> 00:00:06,416\r\nHello there.\r\nSecond line\r\n\r\n"
        "2\r\n01:02:03,5 --> 01:02:04,050 X1:10 X2:20\r\n<i>Later</i>\r\n"
    )

    assert _cues(to_webvtt(srt.encode())) == [
        ["00:00:02.499 --> 00:00:06.416", "Hello there.", "Second line"],
        ["01:02:03.500 --> 01:02:04.050", "<i>Later</i>"],
    ]


def test_cue_text_cannot_carry_markup_or_end_its_cue():
    srt = (
        "1\n00:00:01,000 --> 00:00:02,000\n"
        '<font color="red">Tom & Jerry</font> {\\an8}<script>x</script> --> <b>done</b>\n'
    )

    assert _cues(to_webvtt(srt.encode())) == [
        ["00:00:01.000 --> 00:00:02.000", "Tom &amp; Jerry x --&gt; <b>done</b>"]
    ]


def test_ass_dialogue_becomes_plain_cues_in_time_order():
    ass = (
        "[Script Info]\nTitle: x\n\n[V4+ Styles]\nFormat: Name, Fontname\nStyle: Default,Arial\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:05.20,0:00:07.00,Default,,0,0,0,,{\\i1}Second{\\i0}, with a comma\n"
        "Dialogue: 0,0:00:01.00,0:00:03.5,Default,,0,0,0,,First\\Nline\n"
    )

    assert _cues(to_webvtt(ass.encode())) == [
        ["00:00:01.000 --> 00:00:03.500", "First", "line"],
        ["00:00:05.200 --> 00:00:07.000", "Second, with a comma"],
    ]


def test_a_windows_code_page_file_and_one_with_nothing_readable_still_make_webvtt():
    latin = "1\n00:00:01,000 --> 00:00:02,000\nCaf\xe9\n".encode("cp1252")

    assert _cues(to_webvtt(latin)) == [["00:00:01.000 --> 00:00:02.000", "Café"]]
    assert to_webvtt(b"<MediaContainer/>") == "WEBVTT\n\n"
