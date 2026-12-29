"""The re-authenticate dialog: its message fades in and out, and its phone layout."""

from __future__ import annotations

import re
from functools import partial
from pathlib import Path

import mediaman.web
from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "reauth_harness.js"
_CSS = Path(mediaman.web.__file__).parent / "static" / "css"


_run = partial(run_harness, HARNESS)


def test_a_refusal_and_an_empty_password_fade_the_message_in() -> None:
    out = _run("error")
    assert out["before"] == {"text": "", "on": False}
    assert out["failed"] == {"text": "Password is incorrect", "on": True}
    assert out["required"] == {"text": "Password required.", "on": True}


def test_the_message_fades_out_before_it_is_emptied() -> None:
    out = _run("retry")
    assert out["fading"] == {"text": "Password is incorrect", "on": False}
    assert out["emptied"] == {"text": "", "on": False}


def test_the_message_fades_and_the_buttons_stack_like_the_confirm_dialog_on_a_phone() -> None:
    css = (_CSS / "_settings_pg.css").read_text()
    base = css.split(".reauth-sheet .reauth-msg {")[1].split("}")[0]
    assert "opacity: 0" in base
    assert "transition: opacity var(--dur-fast) var(--ease-out)" in base
    assert re.search(r"\.reauth-msg\.is-shown \{ opacity: 1; \}", css)
    phone = (
        css.split(".reauth-msg.is-shown { opacity: 1; }")[1]
        .split("@media (max-width: 699.98px) {")[1]
        .split("\n}")[0]
    )
    assert "flex-direction: column" in phone
    assert re.search(r"\.reauth-actions \.btn \{ width: 100%; min-height: 44px; \}", phone)
    assert "order: -1" in phone  # the message stays on its own line above the buttons
    # Cancel comes before the main button in the markup, as in the confirm dialog
    js = (_CSS.parent / "js" / "core" / "reauth.js").read_text()
    assert js.index("cancelBtn);") < js.index("confirmBtn);")


def test_dialog_buttons_are_44px_tall_on_a_phone() -> None:
    # every .btn, the dialog's own included, is 44px tall below 700px
    css = (_CSS / "_buttons.css").read_text()
    phone = css.split("@media (max-width: 699.98px) {")[1].split("\n}")[0]
    assert re.search(r"(^|,)\s*\.btn,[^{]*\{ min-height: 44px; \}", phone)


def test_cancelling_the_dialog_returns_focus_to_the_control_that_asked() -> None:
    assert _run("focusReturn") == {"restored": True}


def test_pressing_enter_again_sends_the_password_and_the_protected_request_no_second_time() -> None:
    # the protected request runs twice: refused for want of the password, then with it
    assert _run("again") == {"passwords": 1, "runs": 2}


def test_enter_held_down_after_a_refusal_sends_the_password_no_second_time() -> None:
    assert _run("heldAfterRefusal") == {"held": 1, "pressedAgain": 2}


def test_an_answer_or_a_second_close_after_the_dialog_was_closed_does_nothing() -> None:
    quiet = {"keyboardStays": True, "cancels": 1, "said": ""}
    assert _run("lateAnswer") == {"refused": quiet, "accepted": quiet, "closedAgain": quiet}


_TODAY = " For most changes, mediaman won’t ask again today on this iPhone."


def test_each_proof_has_its_words_and_buttons_and_only_an_admins_passkey_is_said_to_hold() -> None:
    out = _run("words")
    assert {o["title"] for k, o in out.items() if k != "unnamed"} == {"Confirm it’s you"}
    assert out["passkey"]["desc"] == "Use your passkey to delete bob." + _TODAY
    assert out["passkey"]["buttons"] == ["Cancel", "Use passkey"]
    assert out["either"]["desc"] == "Use your passkey to delete bob."
    assert out["either"]["buttons"] == ["Use your password instead", "Cancel", "Use passkey"]
    for plain in ("password", "either:none"):
        assert out[plain]["desc"] == "Enter your password to delete bob."
        assert (out[plain]["buttons"], out[plain]["field"]) == (["Cancel", "Confirm"], True)
    assert out["passkey:none"]["buttons"] == ["Close"]
    assert out["passkey:none"]["desc"].endswith("Open mediaman in another browser to delete bob.")
    assert out["make"]["buttons"] == ["Cancel", "Sign in again"]
    assert out["make"]["desc"].endswith("then you can delete bob.")
    assert not any(o["field"] for k, o in out.items() if k in ("passkey", "either", "make"))
    assert all(o["main"] <= 1 for k, o in out.items() if k != "unnamed")
    assert out["unnamed"] == "Enter your password to go on."


def test_at_another_address_the_dialog_names_the_one_where_the_passkey_works() -> None:
    out = _run("address")
    assert out["passkey@box.lan"] == {
        "desc": "Your passkey works at media.example.com. Open mediaman there to delete bob.",
        "buttons": ["Close"],
        "asked": 0,
    }
    assert out["either@box.lan"] == {
        "desc": "Enter your password to delete bob. Your passkey works at media.example.com.",
        "buttons": ["Cancel", "Confirm"],
        "asked": 0,
    }
    assert out["passkey@media.example.com"]["buttons"] == ["Cancel", "Use passkey"]
    assert out["passkey@media.example.com"]["asked"] == 1


def test_a_sheet_refused_at_once_that_no_press_asked_for_says_nothing() -> None:
    again = "Not confirmed. Try again."
    assert _run("refusals") == {"atOnce": "", "later": again, "pressed": again}


def test_one_touch_sends_the_credential_and_then_the_action() -> None:
    out = _run("touched")
    assert (out["asked"], out["again"]) == (1, 1)
    assert (out["result"], out["runs"]) == ("done", 2)
    assert out["posted"] == ['/api/auth/touch {"id":"c1","credential":{"id":"k"}}']


def test_a_touch_the_server_turns_down_says_why_and_the_next_answers_a_new_challenge() -> None:
    out = _run("turnedDown")
    assert (out["said"], out["result"]) == ("That passkey didn’t work", "done")
    assert [p.split('"id":"')[1][:2] for p in out["posted"]] == ["c1", "c2"]


def test_a_touch_that_lands_after_cancel_is_not_sent() -> None:
    assert _run("lateTouch") == {"result": "reauth_cancelled", "runs": 1, "posted": []}


def test_a_viewer_can_give_the_password_instead_of_the_passkey() -> None:
    out = _run("instead")
    assert out["shown"] == {
        "desc": "Enter your password to turn on two-step.",
        "field": True,
        "said": "",
        "main": "Confirm",
    }
    assert out["result"] == "done"
    assert out["posted"] == ['/api/auth/reauth {"password":"pw"}']


def test_sign_in_again_signs_out() -> None:
    assert _run("signsOut") == ["post /api/auth/logout"]


def test_a_refused_write_no_one_wraps_is_asked_about_once_and_sent_again() -> None:
    out = _run("unwrapped")
    assert out["results"] == [True, True]
    assert out["dialogs"] == 1
    assert out["sent"] == ["POST /api/keep", "DELETE /api/thing"] * 2


def test_a_write_given_up_at_the_dialog_is_not_sent_again() -> None:
    assert _run("givenUp") == {"error": "reauth_cancelled", "sent": ["POST /api/keep"]}


def test_a_read_and_a_call_the_page_makes_by_itself_never_ask() -> None:
    out = _run("unasked")
    assert (out["read"], out["itself"], out["other"]) == (403, 403, 403)
    assert out["dialogs"] == 0
    assert len(out["sent"]) == 3


def test_a_write_inside_run_is_asked_about_once_in_its_words() -> None:
    out = _run("wrapped")
    assert (out["dialogs"], out["result"]) == (1, True)
    assert out["desc"] == "Enter your password to keep it."
    assert out["sent"] == ["POST /api/keep"] * 2


def test_the_dialog_is_named_by_its_title_and_described_by_its_reason() -> None:
    out = _run("named")
    assert out["name"] == "Confirm it’s you"
    assert "password" in out["about"]


def test_the_dialog_holds_the_width_of_the_page_s_scrollbar_until_it_closes() -> None:
    assert _run("bar") == {"held": "15px", "after": None}


def test_a_closed_dialog_leaves_the_keyboard_on_no_field_of_its_own() -> None:
    # Safari scrolls the page to its end when a field is removed with the keyboard in it
    assert _run("letGo") == {"had": True, "kept": False}


def _specificity(selector: str) -> tuple[int, int, int]:
    ids = len(re.findall(r"#[\w-]+", selector))
    classes = len(re.findall(r"\.[\w-]+|\[[^\]]*\]|:(?!:)[\w-]+", selector))
    tags = len(re.findall(r"(?:^|[\s>+~])([a-z][\w-]*)", selector))
    return ids, classes, tags


_MEDIA = re.compile(r"@media([^{]*)\{((?:[^{}]*\{[^{}]*\})*[^{}]*)\}")


def _z_of(selector_matches) -> list[tuple[tuple[int, int, int], int, str | None]]:
    """(specificity, z-index, @media condition or None) of every rule, in any sheet, whose
    selector picks an element as *selector_matches* says, its token resolved to a number."""
    tokens = dict(re.findall(r"--(z-[\w-]+):\s*(\d+);", (_CSS / "_tokens.css").read_text()))
    found = []
    for sheet in _CSS.glob("*.css"):
        css = re.sub(r"/\*.*?\*/", "", sheet.read_text(), flags=re.S)
        blocks = [(None, _MEDIA.sub("", css))]
        blocks += [(m.group(1).strip(), m.group(2)) for m in _MEDIA.finditer(css)]
        for media, rules in blocks:
            for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", rules):
                z = re.search(r"z-index:\s*(?:var\(--(z-[\w-]+)\)|(\d+))\s*;", body)
                if not z:
                    continue
                value = int(tokens[z.group(1)] if z.group(1) else z.group(2))
                found += [
                    (_specificity(sel.strip()), value, media)
                    for sel in head.split(",")
                    if selector_matches(sel.strip())
                ]
    return found


def test_the_dialog_stands_over_the_pane_over_watch_and_a_title_s_page() -> None:
    # The pane over Watch holds Settings; a save there asks for the password over it.
    pane = max(z for _, z, _ in _z_of(lambda sel: sel == ".you"))

    def picks_the_backdrop(sel: str) -> bool:
        *above, last = sel.split()
        own = set(re.findall(r"\.([\w-]+)", last))
        return (
            bool(own)
            and own <= {"modal-backdrop", "reauth-backdrop"}
            and re.fullmatch(r"(?:\.[\w-]+)+", last) is not None
            and all(re.fullmatch(r"html(?:\.has-ttl)?|:root", a) for a in above)
        )

    rules = _z_of(picks_the_backdrop)
    top = max(spec for spec, _, media in rules if media is None)
    # the strongest rules say one height, whatever order the sheets load in, and it is over
    # the pane; a narrower or wider screen's rule as strong may not bring it under
    assert len({z for spec, z, media in rules if spec == top and media is None}) == 1
    assert {(media, z) for spec, z, media in rules if spec >= top and z <= pane} == set()


def test_escape_closes_the_dialog_alone_and_not_the_pane_it_was_opened_over() -> None:
    assert _run("escape") == {
        "whileOpen": [True, True],
        "afterCancel": False,
        "afterPassword": False,
    }


def test_cancel_lets_the_focus_go_for_the_asker_to_take_back() -> None:
    # left on Cancel, it would fall to nothing as the dialog goes, and the save bar keeps
    # only a focus it can see was lost
    assert _run("cancelLetGo") == {"onBody": True}


def test_a_password_is_said_to_be_asked_for_from_the_refusal_until_the_field_is_empty() -> None:
    # [before, on its way, standing], then [once shut, what the field holds]
    assert _run("asking") == {"seen": [False, True, True], "shut": [False, ""]}
