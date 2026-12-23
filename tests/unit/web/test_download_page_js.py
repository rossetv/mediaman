"""What the emailed download page does when Download is pressed and while it waits."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import jinja2
import pytest

from mediaman.domain.engine.current import DOWNLOADS_OFF, STARTING
from mediaman.web.responses import respond_failure
from mediaman.web.routes.download.confirm import _watch_href

HARNESS = Path(__file__).parent / "js/download_page_harness.js"
TEMPLATES = Path(__file__).resolve().parents[3] / "src/mediaman/web/templates"
_SUBMIT = TEMPLATES.parent / "routes/download/submit.py"
_ENV = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES), autoescape=True)
_TRAILER = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
# Both its labels: the sheet shows one of them.
_TRAILER_BUTTON = "Trailer Stop trailer"
_VOID = frozenset({"meta", "link", "img", "input", "br"})

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


class _Spec(HTMLParser):
    """A page's body as the nested arrays the harness builds its DOM from."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[list] = [["root", {}]]

    def handle_starttag(self, tag, attrs):
        node = [tag, {k: v or "" for k, v in attrs}]
        self.stack[-1].append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].append([tag, {k: v or "" for k, v in attrs}])

    def handle_endtag(self, tag):
        while len(self.stack) > 1 and self.stack.pop()[0] != tag:
            pass

    def handle_data(self, data):
        self.stack[-1].append(data)


def _page(**item: object) -> list:
    item = {
        "title": "Film",
        "media_type": "movie",
        "tmdb_id": 7,
        "action": "download",
        "download_state": None,
        "notify_by_email": False,
        "trailer_key": "dQw4w9WgXcQ",
        **item,
    }
    html = _ENV.get_template("download.html").render(
        state="confirm",
        item=item,
        token="t",
        poll_token="p" if item["download_state"] == "queued" else None,
        watch_href=_watch_href(
            item, "movie" if item["media_type"] == "movie" else "tv", item["tmdb_id"]
        ),
    )
    parser = _Spec()
    parser.feed(html[html.index("<main") :])
    return parser.stack[0][2:]


def _run(scenario: str, *args: str, **item: object) -> dict:
    result = subprocess.run(
        ["node", str(HARNESS), scenario, *args],
        input=json.dumps(_page(**item)),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


_LIMITED = "That’s a lot at once. Wait a minute, then try again."


def _failures() -> dict[str, tuple[int, dict]]:
    """Every failure the server answers a press with, by its words."""
    said = re.findall(
        r'respond_failure\(\s*((?:"[^"]*"\s*)+),\s*status=(\d+)', _SUBMIT.read_text("utf-8")
    )
    found = {}
    for literals, status in said:
        message = "".join(re.findall(r'"([^"]*)"', literals))
        found[message] = (
            int(status),
            json.loads(respond_failure(message, status=int(status)).body),
        )
    # Some are not written out in the route: the limiter words one, the engine's accessor others.
    for message, status in ((_LIMITED, 429), (STARTING, 503), (DOWNLOADS_OFF, 503)):
        found[message] = (status, json.loads(respond_failure(message, status=status).body))
    return found


@pytest.fixture(scope="module")
def answers() -> dict:
    return _run("answers", json.dumps(_failures()), notify_by_email=True)


@pytest.fixture(scope="module")
def run() -> dict:
    return _run("run")


@pytest.fixture(scope="module")
def late() -> dict:
    return _run("late", download_state="queued", media_type="tv")


def test_a_title_already_on_its_way_gets_its_progress_and_not_a_failure(answers: dict) -> None:
    seen = answers["queued"]

    assert seen["pill"] == "Looking for a copy" and not seen["alert"]
    assert "already on its way" in seen["line"]
    assert len(seen["polls"]) == 1 and "poll_token=p3" in seen["polls"][0]


def test_a_title_already_on_its_way_promises_the_email_the_answer_says_is_to_come(
    answers: dict,
) -> None:
    assert "send you a mail" in answers["queuedMailed"]["words"]
    assert "send you a mail" not in answers["queued"]["words"]


@pytest.mark.parametrize(
    ("answer", "said", "links", "focus"),
    [
        ("inLibrary", "Already in the library.", ["/movie/film-tmdb7", _TRAILER], "Play"),
        (
            "tracked",
            "Already on the list. There is nothing to download for it right now.",
            [_TRAILER],
            "Already on the list. There is nothing to download for it right now.",
        ),
    ],
)
def test_a_title_already_there_is_said_under_the_button_and_is_no_failure(
    answers: dict, answer: str, said: str, links: list[str], focus: str
) -> None:
    seen = answers[answer]

    assert seen["line"] == said and not seen["alert"]
    assert seen["links"] == links and "Get it" not in seen["buttons"]
    assert seen["focus"] == focus


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ("unanswered", "Could not reach mediaman."),
        ("The download service didn’t take it", "Try again in a moment."),
        (DOWNLOADS_OFF, "Try again in a moment."),
        (STARTING, "Try again in a moment."),
        (_LIMITED, "Try again in a moment."),
    ],
)
def test_a_failure_worth_retrying_keeps_a_button_and_the_focus(
    answers: dict, answer: str, why: str
) -> None:
    seen = answers[answer]

    assert f"Couldn’t start the download. {why}" in seen["words"] and seen["alert"]
    assert seen["buttons"][0] == "Try again" and seen["busy"] is None
    assert seen["focus"] == "Try again"


def test_a_link_that_cannot_work_again_offers_no_retry(answers: dict) -> None:
    for answer, said in (
        ("Token expired or invalid", "This link does not work any more."),
        ("This download link has already been used", "been used already"),
        ("The download service doesn’t know this title.", "Ask whoever sent you this link."),
        (
            "Missing stable media identifier — this download link cannot "
            "be used.  Ask the admin to re-issue it with a TMDB ID.",
            "Ask whoever sent you this link.",
        ),
    ):
        seen = answers[answer]
        assert said in seen["words"] and seen["alert"]
        assert seen["buttons"][0] == "Reload this page" and seen["links"] == ["", _TRAILER]
        assert seen["focus"] == "Reload this page"


def test_no_failure_the_server_words_for_an_admin_reaches_a_guest(answers: dict) -> None:
    failures = _failures()
    assert {status for status, _ in failures.values()} >= {404, 409, 410, 422, 429, 502, 503}

    for message in failures:
        words = answers[message]["words"]
        assert message not in words
        assert not re.search(r"arr\b|TMDB|TVDB|admin|connectivity", words, re.I), words


def test_what_stayed_out_of_a_show_and_why_a_press_was_refused_are_said() -> None:
    out = _run("keptOut")
    for name in ("taken", "waiting", "here"):
        assert "Season 2 stays out." in out[name]["words"], name
        assert not out[name]["alert"], name
    assert "Only an admin can bring it back." in out["refused"]["words"]


def test_a_refusal_that_gives_no_reason_does_not_say_to_try_again(answers: dict) -> None:
    seen = answers["wordless"]

    assert seen["alert"] and "Couldn’t start the download" in seen["words"]
    assert "again" not in seen["words"]


_BUSY = {"label": "Asking…", "busy": "true", "focused": True, "spinner": True}


def test_pressing_keeps_the_focus_sends_once_and_can_be_tried_again() -> None:
    out = _run("retry")

    assert out["first"] == _BUSY
    assert out["failed"]["posted"] == 1
    assert out["second"] == _BUSY
    assert out["done"]["posted"] == 2 and out["to"] == "/download/t"
    assert out["done"]["pill"] == "Looking for a copy" and not out["done"]["alert"]
    assert all("poll_token=p2" in url for url in out["polls"])


def test_the_press_turns_the_one_button_into_the_progress(run: dict) -> None:
    seen = run["searching"]

    assert seen["title"] == "Film" and seen["pill"] == "Looking for a copy"
    assert seen["buttons"] == [_TRAILER_BUTTON] and seen["fill"] == "scaleX(0)"
    assert seen["focus"] == "Looking for a copy"


def test_one_button_goes_from_get_it_to_play(run: dict) -> None:
    said = {name: (seen["pill"], seen["fill"], seen["said"]) for name, seen in run.items()}

    assert said == {
        "searching": ("Looking for a copy", "scaleX(0)", "Looking for a copy"),
        "queued": ("Getting it", "scaleX(0)", "Getting it"),
        "notFound": ("Not available yet", "scaleX(0)", "Not available yet"),
        "downloading": ("5 min left", "scaleX(0.34)", "Downloading"),
        "later": ("Downloading", "scaleX(0.8)", "Downloading"),
        "unanswered": ("Downloading", "scaleX(0.8)", "Downloading"),
        "almost": ("Nearly there", "scaleX(1)", "Nearly there"),
        "arriving": ("Nearly there", "scaleX(1)", "Nearly there"),
        "ready": ("Play", None, "Ready to watch"),
    }
    assert run["ready"]["kind"] == "ready" and run["ready"]["buttons"] == ["Play", _TRAILER_BUTTON]
    assert run["ready"]["links"][0] == "/movie/film-tmdb7" and not run["ready"]["polling"]
    colours = [run[k]["colour"] for k in ("searching", "downloading", "later", "almost", "ready")]
    assert colours == sorted(set(colours)) and colours[-1] == 1


def test_the_sentence_under_it_says_what_is_to_be_expected(run: dict) -> None:
    close = "You can close this page. It carries on by itself."
    assert run["searching"]["line"] == run["downloading"]["line"] == close
    assert "No good copy is out there yet." in run["notFound"]["line"]
    assert "being put in its place" in run["almost"]["line"]
    assert "Plex" in run["arriving"]["line"]
    assert run["ready"]["line"] == "It’s here."


def test_a_service_that_does_not_answer_leaves_the_last_progress_drawn(run: dict) -> None:
    assert run["unanswered"] == run["later"]


@pytest.fixture(scope="module")
def states() -> dict:
    return _run("states", notify_by_email=True)


def test_a_held_download_goes_on_and_one_with_no_room_says_so(states: dict) -> None:
    assert (states["held"]["pill"], states["noRoom"]["pill"]) == ("Getting it", "Waiting for space")
    assert "It carries on by itself." in states["held"]["line"]
    assert "no room for it yet" in states["noRoom"]["line"]


@pytest.mark.parametrize(("name", "pill"), [("waits", "On hold"), ("waitsHeld", "On hold")])
def test_a_folder_that_waits_is_said_as_the_other_places_say_it(
    states: dict, name: str, pill: str
) -> None:
    assert states[name]["pill"] == pill
    assert "The films folder is empty. It waits for an admin." in states[name]["line"]


def test_a_title_that_is_not_coming_soon_says_when_it_might(states: dict) -> None:
    assert states["coming"]["pill"].replace("\xa0", " ").startswith("Out 12 Jan")
    assert "Expected on Tuesday 12 January" in states["coming"]["line"]
    assert states["gaveUp"]["pill"] == "Not available yet"
    assert "once a week" in states["gaveUp"]["line"]
    assert states["room"]["pill"] == "Making room"


def test_a_copy_that_waits_for_room_is_not_said_to_be_downloaded(states: dict) -> None:
    assert states["quietRoom"]["pill"] == "Waiting for space"
    assert "no room for it yet" in states["quietRoom"]["line"]
    assert "Downloaded" not in states["quietRoom"]["line"]


def test_a_copy_that_waits_for_the_download_program_is_not_told_as_not_found(states: dict) -> None:
    assert states["serverDown"]["pill"] == "On hold"
    assert "This one then goes on by itself." in states["serverDown"]["line"]
    assert "NZBGet" not in states["serverDown"]["line"]
    assert states["busy"]["line"].startswith("It’s looked for again by itself.")
    assert "No good copy is out there yet." in states["unnamed"]["line"]
    assert "packs" not in states["unnamed"]["line"]


def test_a_partly_stopped_download_says_how_many_episodes_are_ready(states: dict) -> None:
    assert states["partly"]["line"] == "9 of 10 episodes are ready."
    assert states["partly"]["pill"] == "Play"


def test_nothing_is_said_to_be_looked_for_while_setup_is_not_done(states: dict) -> None:
    assert states["setup"]["pill"] == "Not looking yet"
    assert states["setup"]["line"] == "An admin has to finish setting up downloads."


def test_a_paused_queue_is_told_as_on_hold_not_as_looked_for() -> None:
    seen = _run("paused")
    assert (seen["pill"], seen["said"]) == ("On hold", "On hold")
    assert "carries on" not in seen["line"]


def test_a_show_is_watched_by_its_own_address() -> None:
    ready = _run("run", media_type="tv", trailer_key=None)["ready"]

    assert ready["links"] == ["/show/film-tmdb7"]


def test_a_title_tmdb_does_not_name_is_watched_on_the_watch_page() -> None:
    assert _run("run", tmdb_id=None, trailer_key=None)["ready"]["links"] == ["/"]


def test_the_wide_backdrop_stays_behind_the_title_after_the_press() -> None:
    wide = "https://image.tmdb.org/t/p/w1280/wide.jpg"
    poster = "https://image.tmdb.org/t/p/w500/poster.jpg"
    out = _run("pictures", backdrop_url=wide, poster_url=poster)

    assert out["before"] == out["after"] == [wide, poster, poster]


def test_only_a_link_with_an_email_promises_one(run: dict) -> None:
    promised = _run("run", notify_by_email=True)["searching"]["words"]

    assert "send you a mail" in promised and "send you a mail" not in run["searching"]["words"]


def test_the_episodes_show_which_are_here_and_none_is_a_button() -> None:
    out = _run("episodes", download_state="queued", media_type="tv")

    assert out["none"] == 0
    assert out["coming"]["numbers"] == ["1 moving", "2 waits"]
    assert out["coming"]["pill"] == "5 min left"
    assert out["oneThere"]["numbers"] == ["1 ready", "2 moving", "3 waits"]
    # One there: the button plays, and the numbers stay plain for whoever holds the link.
    assert out["oneThere"]["pill"] == "Play" and out["oneThere"]["links"][0] == "/show/film-tmdb7"
    assert out["oneThere"]["pressable"] == 0
    assert "carries on" not in out["oneThere"]["line"]
    assert (out["several"]["pill"], out["several"]["done"]) == ("5 min left", ["", ""])


@pytest.mark.parametrize(
    ("answer", "pill"),
    [("inLibrary", "Play"), ("This download link has already been used", "Reload this page")],
)
def test_what_takes_the_place_of_the_focused_button_takes_the_focus(
    answers: dict, answer: str, pill: str
) -> None:
    assert answers[answer]["focus"] == pill


def test_with_some_episodes_ready_it_says_those_can_be_watched_and_promises_no_more() -> None:
    out = _run("episodes", download_state="queued", media_type="tv", notify_by_email=True)

    assert "send you a mail" in out["coming"]["line"]
    assert out["oneThere"]["pill"] == "Play"
    assert out["oneThere"]["line"] == "Some episodes can be watched now. The rest follow."


def test_a_ready_title_takes_no_more_answers(late: dict) -> None:
    assert late["ready"]["pill"] == "Play"
    assert "Updates have stopped" not in late["ready"]["words"]


def test_what_becomes_ready_unasked_takes_no_focus(late: dict) -> None:
    assert late["ready"]["focus"] is None


def test_an_answer_that_a_newer_one_overtook_is_not_drawn(late: dict) -> None:
    assert late["overtaken"]["fill"] == "scaleX(0.6)"
    assert "Updates have stopped" not in late["overtaken"]["words"]


def test_a_poll_token_that_ran_out_reloads_the_page_once(late: dict) -> None:
    assert late["reloaded"]["reloads"] == 1
    assert "Updates have stopped" not in late["reloaded"]["words"]
    assert late["expiredAgain"] == 2


def test_a_second_refusal_shows_the_reload_notice_and_does_not_loop(late: dict) -> None:
    assert late["stopped"]["reloads"] == 1


def test_when_updates_stop_the_last_progress_stays_and_a_reload_is_offered(late: dict) -> None:
    seen = late["stopped"]

    assert "Updates have stopped. Reload the page" in seen["words"]
    assert "You can close this page" not in seen["words"]
    assert seen["fill"] == "scaleX(0.34)" and not seen["polling"]


@pytest.fixture(scope="module")
def reconnecting() -> dict:
    return _run("reconnecting", download_state="queued", media_type="tv")


def test_failed_polls_in_a_row_say_so_and_a_good_one_clears_it(reconnecting: dict) -> None:
    assert "Can’t reach" not in reconnecting["twice"]["line"]
    assert (
        "Can’t reach mediaman" in reconnecting["thrice"]["line"]
        and reconnecting["thrice"]["polling"]
    )
    assert "Can’t reach" not in reconnecting["back"]["line"]
    assert "You can close this page" in reconnecting["back"]["line"]


@pytest.fixture(scope="module")
def trailer() -> dict:
    return _run("trailer")


@pytest.fixture(scope="module")
def twice() -> dict:
    return _run("twice")


def test_youtube_is_not_asked_until_the_trailer_is_pressed(trailer: dict) -> None:
    assert trailer["before"]["frames"] == [] and trailer["newTab"]["frames"] == []


def test_the_trailer_plays_sandboxed_from_the_no_cookie_origin(trailer: dict) -> None:
    (frame,) = trailer["on"]["frames"]

    assert frame["src"].startswith("https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?rel=0")
    assert frame["referrerpolicy"] == "strict-origin"
    # popups let the player's own "Watch on YouTube" link open, outside the sandbox
    assert set(frame["sandbox"].split()) == {
        "allow-scripts",
        "allow-same-origin",
        "allow-presentation",
        "allow-popups",
        "allow-popups-to-escape-sandbox",
    }


def test_the_trailer_takes_the_focus_and_gives_it_back(trailer: dict) -> None:
    assert trailer["on"]["inert"] and trailer["on"]["focus"] == "Close trailer"
    assert "watch-btn--grey" in trailer["fading"]["focus"]
    off = trailer["off"]
    assert off["frames"] == [] and not off["on"] and not off["inert"]
    assert "watch-btn--grey" in off["focus"]


def test_buttons_clear_of_the_player_stay_of_use_and_those_under_it_do_not(trailer: dict) -> None:
    assert trailer["on"]["inert"] and not trailer["upright"]["inert"]
    assert trailer["sideways"]["inert"]


def test_focus_the_player_comes_to_lie_over_goes_to_its_close_button(trailer: dict) -> None:
    assert trailer["sideways"]["focus"] == "Close trailer"


def test_a_resize_with_no_trailer_on_leaves_the_buttons_be(trailer: dict) -> None:
    assert not trailer["offResized"]["inert"]


def test_a_trailer_whose_button_is_gone_gives_the_focus_to_the_title(trailer: dict) -> None:
    assert trailer["gone"]["tag"] == "H1" and not trailer["gone"]["on"]


def test_a_trailer_pressed_further_down_the_page_is_brought_into_view(trailer: dict) -> None:
    hero, block, behavior = trailer["scrolled"]

    assert "share-hero" in hero and (block, behavior) == ("start", "auto")


def test_the_button_stops_the_trailer_it_started(trailer: dict) -> None:
    assert not trailer["again"]["on"] and trailer["again"]["frames"] == []
    assert trailer["told"] == ["pauseVideo"]


def test_back_closes_the_trailer_and_forward_opens_it(trailer: dict) -> None:
    assert trailer["entries"] == 2
    assert not trailer["back"]["on"] and trailer["back"]["frames"] == []
    assert trailer["forward"]["on"] and len(trailer["forward"]["frames"]) == 1


def test_a_trailer_that_ends_closes_by_its_own_player_s_word_alone(trailer: dict) -> None:
    assert trailer["played"]["on"] and not trailer["ended"]["on"]


def test_the_video_fades_out_before_it_goes(trailer: dict) -> None:
    assert not trailer["fading"]["on"] and len(trailer["fading"]["frames"]) == 1
    assert trailer["faded"]["frames"] == []


def test_a_reload_under_a_trailer_leaves_no_trailer_s_entry(trailer: dict) -> None:
    assert trailer["reloaded"] == {"state": None, "on": False, "left": True}


def test_a_page_come_back_to_past_its_trailer_lets_the_browser_keep_its_place(
    trailer: dict,
) -> None:
    assert trailer["returned"] == "auto"


@pytest.mark.parametrize("way", ["close", "button", "escape", "end"])
def test_closing_the_trailer_twice_at_once_never_leaves_the_page(way: str, twice: dict) -> None:
    assert twice[way] == {
        "left": False,
        "on": False,
        "barHeld": "none",
        "barAfter": "",
        "opens": True,
        "back": [False, False],
    }


def test_enter_held_on_close_does_not_go_on_to_the_trailer_button(twice: dict) -> None:
    assert twice["enter"] == {"held": True, "typed": False}


def test_an_answer_of_unknown_does_not_clear_reconnecting() -> None:
    seen = _run("reconnectingThenUnknown", download_state="queued", media_type="tv")

    assert "Can’t reach mediaman" in seen["line"]


def test_a_download_somebody_stopped_is_said_so_and_followed_no_more() -> None:
    seen = _run("stopped")

    assert "The download was stopped." in seen["words"] and seen["alert"]
    assert seen["buttons"][0] == "Reload this page" and not seen["polling"]


def test_while_setup_lacks_something_the_link_says_so_and_promises_nothing() -> None:
    out = _run("setup", notify_by_email=True)
    for case in ("taken", "refused", "waiting"):
        words = out[case]["words"]
        assert "searched for yet" in words, case
        assert "carries on" not in words and "Try again" not in words, case
        assert "Looking for a copy" not in words and out[case]["polls"] == [], case


def test_an_ask_that_was_taken_before_setup_is_finished_is_not_drawn_as_an_error() -> None:
    out = _run("setup", notify_by_email=True)
    for case in ("taken", "waiting"):
        assert not out[case]["alert"] and "Reload" not in out[case]["words"], case
    assert out["refused"]["alert"]


def test_a_title_waiting_its_turn_says_it_is_looked_for_when_that_comes() -> None:
    turn = _run("states")["turn"]

    assert turn["pill"] == "Looking for a copy"
    assert turn["line"].startswith("It’s looked for by itself when its turn comes.")


def test_a_title_that_is_here_and_cannot_play_says_so_and_is_still_asked_after() -> None:
    out = _run("unplayable")

    held = out["held"]
    assert (held["pill"], held["line"]) == (
        "Can’t play yet",
        "It’s here, but Plex isn’t set up yet.",
    )
    assert held["polling"]
    assert out["then"] == "Play"


def test_get_pressed_for_a_title_that_cannot_play_offers_no_play() -> None:
    pressed = _run("unplayable")["pressed"]

    assert (pressed["pill"], pressed["line"]) == (
        "Can’t play yet",
        "It’s here, but Plex isn’t set up yet.",
    )
    assert "Play" not in pressed["buttons"] and not pressed["alert"]
