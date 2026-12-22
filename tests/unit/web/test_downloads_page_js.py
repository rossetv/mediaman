"""The shared modal and the re-authenticate dialog.

The real scripts run under node against a small fake DOM, so these check what
a person ends up seeing, not how the scripts are written.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "downloads_harness.js"


def _run(scenario: str) -> dict:
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_shared_modal_plays_its_exit_before_it_hides() -> None:
    out = _run("modal")
    assert out["initial"] == {"hidden": True, "closing": False, "aria": None}
    assert out["opened"] == {"hidden": False, "closing": False, "aria": "false"}
    # closing is decided at once: focus is handed back before the exit ends
    assert out["closing"] == {"hidden": False, "closing": True, "aria": "true"}
    assert out["a11yAtClose"] == ["opened", "closed"]
    # the sheet's own animation does not end the exit; the backdrop's does
    assert out["sheetEnd"] == out["closing"]
    assert out["closed"] == {"hidden": True, "closing": False, "aria": "true"}
    # with no animationend, the fallback timer ends it
    assert out["afterTimer"] == {"hidden": True, "closing": False, "aria": "true"}
    assert out["plainShown"] is False


def test_reopening_a_closing_modal_cancels_the_exit() -> None:
    out = _run("modalReopen")
    assert out["reopened"] == {
        "hidden": False,
        "closing": False,
        "aria": "false",
        "timers": 0,
        "listeners": 0,
    }
    assert out["afterLateEnd"] == {"hidden": False, "closing": False, "aria": "false"}
    assert out["closingAgain"]["closing"] is True
    assert out["closed"]["hidden"] is True


def test_the_shared_modal_hides_at_once_under_reduced_motion() -> None:
    out = _run("modalReduced")
    assert out == {"opened": False, "hidden": True, "closing": False, "aria": "true", "timers": 0}


def test_the_watch_admin_dialogs_fade_out_before_they_hide() -> None:
    out = _run("modalKeepOverlay")
    assert out["opened"] == {"active": True, "closing": False}
    # still shown (and still `active`) while the exit plays
    assert out["closing"] == {"active": True, "closing": True}
    assert out["closed"] == {"active": False, "closing": False}
    # reopening during the exit cancels it and leaves no timer behind
    assert out["reopened"] == {"active": True, "closing": False, "timers": 0}
    # reduced motion hides at once, with no timer
    assert out["reduced"] == {"active": False, "closing": False, "timers": 0}


def test_escape_closes_a_modal_every_time_it_is_opened() -> None:
    out = _run("modalEscape")
    assert out["secondOpen"] == "true"
    assert out["thirdOpen"] == "true"
    assert out["listeners"] == 1


def test_the_reauth_dialog_leaves_through_the_shared_fade() -> None:
    out = _run("reauth")
    assert out["opened"] == {"hidden": False, "closing": False}
    # cancelling starts the fade and reports the cancel, the node stays until it ends
    assert out["closing"] == {"attached": True, "closing": True, "cancelled": 1}
    assert out["gone"] == 0
    assert out["cancelledAfterEsc"] == 2


def test_closing_the_reauth_dialog_while_the_password_is_checked_runs_nothing() -> None:
    out = _run("reauthCancelDuringCheck")
    assert out["calls"] == 1
    assert out["code"] == "reauth_cancelled"
    assert out["value"] is None


def test_a_second_reauth_cancels_the_first() -> None:
    out = _run("reauthSecond")
    assert out["first"] == "reauth_cancelled"
    assert out["second"] is None
    assert out["dialogs"] == 1
