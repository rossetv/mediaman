"""A service card's Test sends what the card holds when it holds values not saved."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "settings_test_typed_harness.js"


@pytest.fixture(scope="module")
def out() -> dict:
    return run_harness(HARNESS)


def test_typed_values_are_sent_and_the_button_says_test(out) -> None:
    typed = out["typed"]
    assert typed["posts"] == [
        ["/api/settings/test/plex", {"plex_url": "http://10.0.0.9:32400", "plex_token": "typed"}]
    ]
    assert typed["button"]["label"] == "Test"
    assert typed["toasts"] == []
    assert "ok" in typed["pill"].split()


def test_a_card_with_no_edits_tests_the_saved_settings(out) -> None:
    assert out["clean"]["posts"] == [["/api/settings/test/plex"]]
    assert out["clean"]["asked"] == []


def test_a_shut_password_dialog_puts_back_the_saved_settings_answer(out) -> None:
    cancelled = out["cancelled"]
    assert len(cancelled["asked"]) == 1
    assert cancelled["posts"] == [["/api/settings/test/plex?auto=1"]]
    assert cancelled["button"] == {"label": "Test", "after": "Test", "disabled": False}
    assert "ok" in cancelled["pill"].split()


def test_another_mail_provider_is_tested_with_its_own_fields_and_says_why_it_failed(out) -> None:
    other = out["otherMail"]
    assert other["button"]["label"] == "Test"
    [(url, body)] = other["posts"]
    assert url == "/api/settings/test/email"
    assert body["mail_provider"] == "smtp" and body["smtp_host"] == "mail.example.com"
    assert body["smtp_password"] == ""
    assert not any(key.startswith("mailgun") for key in body)
    assert len(other["toasts"]) == 1 and "Can’t reach it." in other["toasts"][0]
    # the card is still headed by the saved provider, which is not the one tested
    said = [*other["asked"], other["announced"], *other["toasts"]]
    assert not any("Mailgun" in words for words in said)


@pytest.mark.parametrize("when", ["whileTyped", "whileSaved", "afterTyped"])
def test_another_read_does_not_take_the_place_of_a_pressed_test(out, when) -> None:
    assert "err" in out[when].split()


def test_another_read_is_shown_once_a_test_of_the_saved_values_is_over(out) -> None:
    assert "ok" in out["afterSaved"].split()


def test_a_service_that_goes_on_failing_is_asked_less_and_less_often(out) -> None:
    assert out["failing"] == [0, 1, 3, 8, 18, 28, 38]


def test_a_success_brings_the_next_failure_s_test_back_to_a_minute(out) -> None:
    assert out["mended"] == [0, 1, 3, 8, 60, 61, 63]


def test_the_page_s_own_test_that_is_rate_limited_keeps_what_is_shown(out) -> None:
    assert "err" in out["limitedFailing"].split()
    assert out["limitedHealthy"]["autos"] == [0, 60]
    assert "ok" in out["limitedHealthy"]["pill"].split()


def test_a_pressed_test_that_is_rate_limited_says_so(out) -> None:
    assert "warn" in out["limitedPress"].split()


@pytest.mark.parametrize("when", ["discarded", "discardedHeld"])
def test_an_answer_of_typed_values_that_were_discarded_gives_way_to_the_saved_ones(
    out, when
) -> None:
    assert out[when]["posts"] == [["/api/settings/test/omdb?auto=1"]]
    assert "ok" in out[when]["pill"].split()
