"""History's filter fields are big enough on a touch screen that iOS does not zoom in on them.

These read the stylesheet rules that carry that, since no layout engine runs here.
"""

from __future__ import annotations

import pytest

from tests.unit.web._css import px, style


@pytest.mark.parametrize("field", [".hx-menu__f input", ".hx-dates input"])
def test_a_filter_field_is_16px_on_any_touch_screen(field: str) -> None:
    # A tablet is wider than the phone layout, so only the pointer says it is touched.
    assert px(style(field, "_history.css", "(pointer: coarse)")["font-size"]) >= 16
