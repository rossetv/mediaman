"""The home page's notice of an empty library gives way, without a reload, to what arrives."""

from __future__ import annotations

from pathlib import Path

CSS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css/_watch.css"


def test_a_title_asked_for_that_can_be_played_takes_the_empty_library_notice_away() -> None:
    assert (
        ".watch-rows:has(.asked-row :is(.is-playable, "
        '[data-asked-state="new"], [data-asked-state="ready"])) > .watch-empty { display: none; }'
    ) in CSS.read_text(encoding="utf-8")
