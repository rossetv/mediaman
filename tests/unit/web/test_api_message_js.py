"""MM.api.messageOf on the bodies a failed request can carry."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).parent / "js" / "api_message_harness.js"


def _message(body: dict, status: int) -> str:
    out = subprocess.run(
        ["node", str(HARNESS), json.dumps(body), str(status)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout)


_LIST = {"detail": [{"loc": ["body", "tmdb_id"], "msg": "field required", "type": "missing"}]}


@pytest.mark.parametrize(
    ("status", "body", "said"),
    [
        (502, {"message": "Too many."}, "Too many."),
        (422, {"detail": "Choose at least one season."}, "Choose at least one season."),
        (404, {"detail": "It’s no longer in the queue."}, "It’s no longer in the queue."),
        (401, {"detail": "Not authenticated"}, "FALLBACK"),
        (401, {"detail": "Not authenticated."}, "FALLBACK"),
        (404, {"detail": "Not Found"}, "FALLBACK"),
        (405, {"detail": "Method Not Allowed"}, "FALLBACK"),
        (422, {"detail": "Invalid progress body"}, "FALLBACK"),
        (422, {"detail": "media_type must be 'movie' or 'tv'"}, "FALLBACK"),
        (500, {"detail": "Something broke."}, "FALLBACK"),
        (422, _LIST, "FALLBACK"),
        (422, {"detail": ""}, "FALLBACK"),
        (422, {}, "FALLBACK"),
    ],
)
def test_a_failure_shows_its_message_or_a_sentence_written_for_people(status, body, said) -> None:
    assert _message(body, status) == said


def test_a_change_given_up_at_the_dialog_is_said_as_not_done() -> None:
    said = _message({"reauth_required": True}, 403)

    assert said == "Not done: confirm it’s you first."
