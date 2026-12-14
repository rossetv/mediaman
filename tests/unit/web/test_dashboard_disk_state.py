"""What state a disk shows while a notice about it is still in place."""

from types import SimpleNamespace

import pytest

from mediaman.web.repository.dashboard import NoticeRow
from mediaman.web.routes.dashboard._data import _disk_state


def _figures(*, trusted: bool, held_by: str | None = None):
    return SimpleNamespace(disk=SimpleNamespace(trusted=trusted), held_by=held_by)


def _notice(kind: str) -> NoticeRow:
    return NoticeRow("/media/tv", kind, None, None, None, None)


def test_a_readable_disk_with_an_untrusted_notice_still_shows_stopped() -> None:
    assert _disk_state(_figures(trusted=True), _notice("untrusted")) == "untrusted"


@pytest.mark.parametrize(
    ("trusted", "notice", "expected"),
    [
        (False, None, "untrusted"),
        (True, None, "ok"),
        (True, _notice("stopped"), "stopped"),
        (True, _notice("waiting"), "waiting"),
    ],
)
def test_other_states_are_unchanged(trusted, notice, expected) -> None:
    assert _disk_state(_figures(trusted=trusted), notice) == expected
