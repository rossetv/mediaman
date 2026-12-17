"""The code inside the setup page's command box wears the box's own monospace stack, not the
browser's plain `monospace`."""

from __future__ import annotations

from tests.unit.web._css import style


def test_the_code_in_the_stop_box_takes_the_boxs_font() -> None:
    assert style(".su-code pre code", "_setup.css").get("font") == "inherit"
