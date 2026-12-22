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


def test_an_unreachable_plex_is_named_with_the_address_and_port_typed(out: dict[str, Any]) -> None:
    assert not out["refused"]["ok"]
    assert "Couldn’t reach Plex at 192.168.1.20:32401" in out["refused"]["text"]


def test_localhost_is_explained_whichever_way_it_was_refused(out: dict[str, Any]) -> None:
    assert "localhost is mediaman itself" in out["localhost"]["text"]


def test_each_tester_code_gets_its_own_words(out: dict[str, Any]) -> None:
    assert "Plex didn’t answer in time" in out["timeout"]["text"]
    assert "Plex didn’t accept that token" in out["authPlex"]["text"]
    assert "it isn’t Plex. Check the port" in out["notPlex"]["text"]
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
    assert out["bodyPlex"] == {"plex_url": "http://10.0.0.4:32400", "plex_token": "****"}


def test_a_new_download_client_is_given_the_categories_releases_are_sent_in(
    out: dict[str, Any],
) -> None:
    client = out["client"]
    assert client["added"] == {
        "kind": "nzbget",
        "name": "NZBGet",
        "url": "http://10.0.0.4:6789",
        "username": "control",
        "password": "s3cret",
        "category_movie": "mm-movies",
        "category_tv": "mm-tv",
    }
    # An anime category only where there is an anime folder to check it against.
    assert client["anime"] == "mm-anime"


def test_a_saved_client_is_sent_only_what_changes_and_keeps_its_password(
    out: dict[str, Any],
) -> None:
    client = out["client"]
    assert client["same"] is None
    assert client["off"] == {
        "url": "http://10.0.0.4:6789",
        "username": "control",
        "enabled": True,
    }
    assert client["moved"] == {"url": "http://10.0.0.9:6789", "username": "control"}


def test_the_download_clients_test_says_connected_or_only_what_is_wrong(
    out: dict[str, Any],
) -> None:
    fine, problem, slower = out["clientWords"]
    assert fine == {"ok": True, "lines": ["Saved. Connected to NZBGet"]}
    assert problem == {"ok": False, "tone": "bad", "lines": ["Saved.", "No category.", "Copied."]}
    # Imports that will be copied still work.
    assert slower["ok"] is True and slower["tone"] == "wait"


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


def test_each_import_refusal_is_said_in_plain_words_with_the_folders_named(
    out: dict[str, Any],
) -> None:
    words = out["words"]
    assert "/media/films, /media/tv" in words["missing_roots"]
    assert "Mount each one" in words["missing_roots"]
    assert "Mount it" in out["oneRoot"]
    assert "restarted" in words["expired"]
    assert "free space" in words["no_room"]
    # No two refusals read alike, and a code the page does not know never shows as itself.
    assert len({words[c] for c in words if c != "nonsense"}) == len(words) - 1
    assert "nonsense" not in words["nonsense"]


def test_import_progress_names_the_phase_and_counts_only_where_the_total_is_known(
    out: dict[str, Any],
) -> None:
    reading, adding, libs, sync, over = out["phases"]
    assert reading == {"text": "Reading Sonarr…", "count": "", "pct": None}
    assert adding == {"text": "Adding titles…", "count": "1,200 of 5,000 titles", "pct": 24}
    assert libs["count"] == "1 of 2 libraries"
    assert sync["text"] == "Reading your Plex libraries…"
    # A count past its total never fills the bar beyond full.
    assert over["pct"] == 100


def test_the_import_check_sends_only_the_apps_typed_and_trims_them(out: dict[str, Any]) -> None:
    fill = out["fill"]
    assert fill["sonarr"] == {
        "body": {"sonarr": {"url": "http://10.0.0.5:8989", "key": "k1"}},
        "problem": None,
    }
    assert set(fill["both"]["body"]) == {"sonarr", "radarr"}
    assert fill["none"]["problem"]["id"] == "src-sonarr-url"
    # Half an app is a problem on the field that is missing, never sent.
    assert fill["noKey"]["problem"]["id"] == "src-radarr-key"
    assert fill["noUrl"]["problem"]["id"] == "src-sonarr-url"
    assert fill["noKey"]["body"] == {}


def test_a_folder_map_typed_is_sent_with_the_apps_trimmed(out: dict[str, Any]) -> None:
    assert out["fill"]["mapped"]["body"] == {
        "sonarr": {"url": "http://s", "key": "a"},
        "root_map": "/tv=/media/tv\n/films=/media/films",
    }


def test_only_the_root_folders_mediaman_cannot_see_are_listed_as_missing(
    out: dict[str, Any],
) -> None:
    assert out["missing"] == ["/b", "/c"]


def test_a_poll_never_has_two_calls_out_however_often_the_page_comes_back_into_view(
    out: dict[str, Any],
) -> None:
    watch = out["watch"]
    assert watch["showWhileAsking"] == 1
    assert watch["showWhileWaiting"] == 1
    # A wait that ends while the page is hidden asks once the page is looked at again.
    assert watch["dueWhileHidden"] == 1
    assert watch["backInView"] == 2
    assert watch["afterTheLast"] == 2


def test_an_import_refused_because_setup_finished_says_so(out: dict[str, Any]) -> None:
    assert "finished" in out["words"]["setup_done"]


def test_a_missing_folder_already_listed_above_is_pointed_to_not_named_again(
    out: dict[str, Any],
) -> None:
    both, one = out["listedRoots"]
    assert "/media/films" not in both and "/media/films" not in one
    assert "folders marked above" in both and "folder marked above" in one


def test_an_unreachable_app_or_refused_address_is_said_in_the_servers_words(
    out: dict[str, Any],
) -> None:
    own = out["ownWords"]
    assert "Radarr refused the API key" in own["unreachable"]
    assert "Sonarr" in own["badUrl"]
    # With no words from the server, the page's own; a failure's text is never shown as is.
    assert own["bare"] == out["words"]["unreachable"]
    assert own["failed"] == out["words"]["failed"]


def test_no_import_words_tell_the_person_to_run_it_again(out: dict[str, Any]) -> None:
    assert not [w for w in out["words"].values() if "run it again" in w.lower()]
    # Nor do the server's own words, which the command line shares.
    kept = out["ownWords"]["kept"]
    assert "Radarr stopped answering" in kept and "run it again" not in kept.lower()


def test_the_last_page_names_what_is_missing_and_never_says_all_is_connected(
    out: dict[str, Any],
) -> None:
    lede = out["doneLede"]
    assert "Everything" not in lede["gaps"]["text"]
    assert "indexer" in lede["gaps"]["text"] and "TMDB" in lede["gaps"]["text"]
    assert lede["clientSetUpSince"]["text"] == lede["fine"]["text"] == "Everything is connected."


def test_the_last_page_says_a_client_is_switched_off_and_not_that_none_is_set_up(
    out: dict[str, Any],
) -> None:
    text = out["doneLede"]["switchedOff"]["text"]
    assert "switched off" in text and "no download client" not in text
