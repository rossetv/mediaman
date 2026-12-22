"""The Indexers form's date field, run under node against a small fake DOM."""

from __future__ import annotations

from tests.unit.web.test_settings_engine_media_js import _run


def test_clear_empties_the_expiry_date_without_focusing_it_and_so_opening_a_picker() -> None:
    assert _run("clearExpiry") == {"value": "", "dateFocused": False, "heldInForm": True}
