"""What the setup page says of each check's answer, what a check sends, and the web address check."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "setup_harness.js"


@pytest.fixture(scope="module")
def out() -> dict[str, Any]:
    result = run_node(HARNESS, timeout=60)
    assert result.returncode == 0, result.stderr
    answers: dict[str, Any] = json.loads(result.stdout)
    return answers


def test_a_passed_check_names_the_app_it_reached(out: dict[str, Any]) -> None:
    assert out["ok"] == {"ok": True, "text": "Connected to Radarr"}


def test_an_unreachable_app_is_named_with_the_address_and_port_typed(out: dict[str, Any]) -> None:
    assert not out["refused"]["ok"]
    assert "Couldn’t reach Radarr at 192.168.1.20:7879" in out["refused"]["text"]


def test_localhost_is_explained_whichever_way_it_was_refused(out: dict[str, Any]) -> None:
    assert "localhost is mediaman itself" in out["localhost"]["text"]


def test_each_tester_code_gets_its_own_words(out: dict[str, Any]) -> None:
    assert "Sonarr didn’t answer in time" in out["timeout"]["text"]
    assert "Plex didn’t accept that token" in out["authPlex"]["text"]
    assert "it isn’t Plex. Check the port" in out["notPlex"]["text"]
    assert "it isn’t NZBGet" in out["badReply"]["text"]
    assert "HTTP 502" in out["http"]["text"]


def test_every_refused_address_code_says_the_address_cannot_be_used(out: dict[str, Any]) -> None:
    assert {w["text"] for w in out["urls"]} == {
        "mediaman can’t use that address. Use http:// or https:// and the machine’s name or IP."
    }


def test_a_wait_reads_as_one_and_a_server_sentence_is_never_shown_raw(out: dict[str, Any]) -> None:
    for case in ("limit", "offline", "cancelled"):
        assert out[case]["tone"] == "wait", case
    assert "Wait a minute" in out["limit"]["text"]
    assert "required" not in out["unknown"]["text"]


def test_mail_answers_name_the_server_port_or_provider(out: dict[str, Any]) -> None:
    # An empty port is the one the chosen security uses.
    assert out["smtpOk"] == {"ok": True, "text": "Connected to smtp.example.com", "sub": "port 465"}
    assert "smtp.example.com on port 465" in out["smtpRefused"]["text"]
    assert "user name and password" in out["smtpAuth"]["text"]
    assert "Couldn’t find smtp.example.com" in out["hostNotFound"]["text"]
    assert out["mailgunAuth"]["text"].startswith("Mailgun didn’t accept that key")
    assert out["sesOk"]["sub"] == "from a@b.c"


def test_a_check_sends_only_its_own_typed_keys_and_no_empty_secret(out: dict[str, Any]) -> None:
    # An empty secret left out keeps the saved one; a mask is sent for the server to keep it.
    assert out["bodyMail"] == {"mail_provider": "ses", "ses_region": "eu-west-1"}
    assert out["bodyNzbget"] == {"nzbget_url": "http://10.0.0.4:6789", "nzbget_password": "****"}


def test_the_web_address_needs_a_scheme_and_no_user_name(out: dict[str, Any]) -> None:
    empty, bare, ftp, creds, good = out["base"]
    assert "skip this for now" in empty["text"]
    assert "Start it with http:// or https://" in bare["text"]
    assert not ftp["ok"]
    assert "user name and password" in creds["text"]
    assert good == {"ok": True}


def test_a_passed_plex_check_names_the_server_and_its_version(out: dict[str, Any]) -> None:
    assert out["plexOk"] == {
        "ok": True,
        "text": "Connected to Living room",
        "sub": "Plex Media Server 1.41",
    }
    assert out["plexOkUnnamed"]["text"] == "Connected to Plex"


def test_a_name_that_does_not_resolve_is_told_so_not_sent_to_the_scheme_hint(
    out: dict[str, Any],
) -> None:
    text = out["notFound"]["text"]
    assert text.startswith("mediaman couldn’t reach that name") and "plexx.lan" in text
    assert "http://" not in text
