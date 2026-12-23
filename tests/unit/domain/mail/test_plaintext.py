"""Tests for the plain-text rendering of HTML mail."""

from mediaman.domain.mail.plaintext import html_to_text


def test_the_mail_s_parts_stand_apart_and_the_lines_of_one_together():
    html = "<table><tr><td><h1>Ready</h1><p>Film</p><div><p>1 h</p></div></td><td>Next</td></tr></table>"

    assert html_to_text(html) == "Ready\nFilm\n1 h\n\nNext\n"


def test_a_button_stays_with_the_words_above_it_and_has_room_after_it():
    html = (
        '<p>Dune</p><table><tr><td class="bc"><a class="bt" href="https://mm.example/p">Play</a>'
        "</td></tr></table><p>A desert.</p>"
    )

    assert html_to_text(html) == "Dune\nPlay (https://mm.example/p)\n\nA desert.\n"


def test_what_is_hidden_from_readers_is_left_out_and_what_follows_it_is_not():
    html = (
        '<table><tr><td aria-hidden="true"><table><tr><td>Dune<br></td></tr></table>'
        '<a href="https://mm.example/x">link</a></td><td>Dune</td></tr></table>'
        '<img aria-hidden="true" src="p.jpg"><p>Keep</p>'
    )

    assert html_to_text(html) == "Dune\nKeep\n"


def test_a_link_s_label_for_readers_names_it_in_the_text():
    html = '<a href="https://mm.example/d/1" aria-label="Download Dune"><b>Download</b></a>'

    assert html_to_text(html) == "Download Dune (https://mm.example/d/1)\n"


def test_a_title_cannot_draw_a_blank_line():
    html = '<p>Du\0ne</p><a href="https://mm.example/d" aria-label="Play Du\0ne">Play</a>'

    assert html_to_text(html) == "Dune\nPlay Dune (https://mm.example/d)\n"
