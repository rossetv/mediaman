"""Why a download or an indexer failed, in words for a person."""

from __future__ import annotations

import pytest

from mediaman.domain.engine import restart
from mediaman.domain.engine.failures import DELETED_BY_HAND
from mediaman.domain.engine.importing import run, watcher
from mediaman.domain.engine.indexers.newznab import failure_code, plain_failure
from mediaman.domain.engine.reasons import plain_reason


@pytest.mark.parametrize(
    ("kept", "words"),
    [
        (run.UNREAD_RUNTIME, "may be broken or not a video"),
        (run.NOT_A_VIDEO, "broken or not a video"),
        (run.NO_VIDEO, "no video in it"),
        (run.NOT_UNPACKED, "didn’t unpack"),
        (f"{run.CANNOT_READ}: [Errno 13] Permission denied: '/x'", "can’t read"),
        (watcher.MISSING, "disappeared from NZBGet"),
        (watcher.REMOVED_BEFORE_IMPORT, "removed from NZBGet"),
        (restart.LOST_SEND, "restarted"),
        ("par FAILURE; unpack FAILURE", "couldn’t be repaired"),
        ("par SUCCESS; unpack PASSWORD", "password"),
        ("no_room: [Errno 28] No space left", "library disk is full"),
        ("failed: Indexer A: HTTP 522 from the indexer", "couldn’t be fetched"),
        ("Indexer A: the release is gone (404)", "no longer offers"),
        ("ConnectionError", "couldn’t be fetched"),
    ],
)
def test_a_kept_reason_is_told_in_plain_words(kept, words):
    said = plain_reason(kept)

    assert words in said
    assert "Error" not in said and "_" not in said


def test_words_already_written_for_people_are_shown_as_they_are():
    assert plain_reason(DELETED_BY_HAND) == DELETED_BY_HAND


@pytest.mark.parametrize(
    ("kept", "words"),
    [
        ("NewznabIndexerError: Example: HTTP 522 from the indexer", "trouble of its own"),
        ("NZB fetch failed: Example: HTTP 503 from the indexer", "trouble of its own"),
        ("timeout", "not answering"),
        ("NewznabIndexerError: Example: HTTP 0 from the indexer (timed out)", "not answering"),
        ("NewznabIndexerError: Example: HTTP 0 from the indexer (name not found)", "be found"),
        ("NewznabIndexerError: Example: HTTP 0 from the indexer (address refused)", "may not"),
        ("credentials refused", "API key"),
        ("rate limited", "limit is used up"),
        ("NewznabIndexerError: Example: HTTP 404 from the indexer", "nothing is at"),
        ("NewznabIndexerError: unreadable response (ParseError)", "like an indexer"),
        ("KeyError: 'title'", "didn’t answer properly"),
    ],
)
def test_why_an_indexer_failed_is_told_in_plain_words_with_no_class_name(kept, words):
    said = plain_failure(kept)

    assert words in said
    assert "Error" not in said


@pytest.mark.parametrize(
    ("kept", "words"),
    [
        ("[Errno 28] No space left on device: '/media/tv/Example Show/a.mkv'", "disk is full"),
        ("[Errno 13] Permission denied: '/media/tv/a.mkv' -> '/media/tv/b.mkv'", "allowed"),
        ("[Errno 5] Input/output error: '/media/tv/a.mkv'", "disk reported an error"),
    ],
)
def test_a_disk_fault_is_told_without_the_path_or_file_name(kept, words):
    said = plain_reason(kept)

    assert words in said and "/" not in said and "mkv" not in said


def test_an_indexer_that_gave_no_answer_is_never_told_as_an_http_status():
    kept = "Example: HTTP 0 from the indexer"

    assert plain_failure(kept) == "its site did not answer"
    assert plain_reason(kept) == "Example: its site did not answer"
    said = "Example: no answer from the indexer (timed out)"
    assert plain_reason(said) == "Example: its site did not answer"


@pytest.mark.parametrize(
    ("kept", "code"),
    [
        ("credentials refused", "key"),
        ("NewznabIndexerError: Example: HTTP 401 from the indexer", "key"),
        ("NewznabIndexerError: Example: indexer error 100: nope", "key"),
        ("NewznabIndexerError: Example: HTTP 0 from the indexer (name not found)", "name"),
        ("NewznabIndexerError: Example: HTTP 0 from the indexer (address refused)", "refused"),
        ("NewznabIndexerError: Example: HTTP 404 from the indexer", "path"),
        ("timeout", "silent"),
        ("NewznabIndexerError: Example: HTTP 0 from the indexer (no connection)", "silent"),
        ("NewznabIndexerError: Example: HTTP 522 from the indexer", "silent"),
        ("rate limited", "limited"),
        ("NewznabIndexerError: unreadable response (ParseError)", "fault"),
        ("KeyError: 'title'", "fault"),
    ],
)
def test_a_kept_reason_tells_which_kind_of_failure_it_was(kept, code):
    assert failure_code(kept) == code
