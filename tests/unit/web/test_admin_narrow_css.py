"""Settings lets its boxes shrink, so a very narrow screen does not scroll sideways.

These read the stylesheet rules that carry that, since no layout engine runs here.
"""

from __future__ import annotations

from tests.unit.web._css import style

PANELS = "_settings_pg_panels.css"


def test_a_long_recipient_address_wraps_instead_of_being_cut() -> None:
    label = style(".setg-pg .recipient-item label", PANELS)
    assert label["overflow-wrap"] == "anywhere"
    assert label.get("white-space") != "nowrap" and "text-overflow" not in label
