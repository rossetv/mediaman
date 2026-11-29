"""A read that finds the session ended leads to a sign-in page that says so."""

from __future__ import annotations

import pytest

from tests.unit.web.test_api_redirect_js import _redirect, _run


@pytest.mark.parametrize(
    "answer",
    [{"status": 401, "body": {"detail": "Not authenticated"}}, _redirect("/login?next=%2Fapi%2Fx")],
    ids=["answered 401", "redirected to sign-in"],
)
def test_a_session_found_ended_leads_to_sign_in_that_says_so_and_back(answer):
    assert _run(answer=answer)["href"] == "/login?out=expired&next=%2Fsettings"


def test_on_the_landing_page_it_still_says_so_with_no_page_to_go_back_to():
    out = _run(pathname="/", answer={"status": 401, "body": {"detail": "Not authenticated"}})
    assert out["href"] == "/login?out=expired"
