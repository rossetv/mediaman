"""Pictures that sit off screen load as they near it, the hero picture comes first, and small
pictures ask the smallest TMDB size."""

from __future__ import annotations

import json
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from tests.helpers.node_batch import run_node

_JS = Path(__file__).parent / "js"
_TEMPLATES = Path(__file__).parents[3] / "src" / "mediaman" / "web" / "templates"
_ENV = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=True)


def _run(harness: str, scenario: str):
    result = run_node(_JS / harness, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_an_avatar_picture_loads_lazily_and_decodes_off_the_main_thread() -> None:
    html = _ENV.get_template("_avatar.html").module.avatar("ana", "/api/avatar/1")
    assert 'loading="lazy"' in html
    assert 'decoding="async"' in html


def test_an_avatar_photo_is_asked_for_at_the_size_it_is_drawn_at_and_a_drawing_at_none() -> None:
    avatar = _ENV.get_template("_avatar.html").module.avatar

    assert 'src="/api/avatars/3?v=ab&amp;s=96"' in avatar("ana", "/api/avatars/3?v=ab", 96)
    assert 'src="/api/avatars/3?v=ab"' in avatar("ana", "/api/avatars/3?v=ab")
    assert 'src="/static/avatars/avatar-01.svg"' in avatar(
        "ana", "/static/avatars/avatar-01.svg", 96
    )


def test_the_hero_backdrop_is_fetched_first_and_never_lazily() -> None:
    art = {"backdrop_url": "/a/b.jpg", "poster_url": "/a/p.jpg"}
    html = _ENV.get_template("_watch_hero.html").module.pictures(art)
    backdrop = next(t for t in html.split("<img") if "watch-banner__bg--art" in t)
    assert 'fetchpriority="high"' in backdrop
    assert 'decoding="async"' in backdrop
    assert "loading=" not in backdrop


def test_the_hero_poster_stand_ins_stay_lazy_and_decode_off_the_main_thread() -> None:
    html = _ENV.get_template("_watch_hero.html").module.pictures({"poster_url": "/a/p.jpg"})
    posters = html.split("<img")[1:]
    assert len(posters) == 2
    assert all('loading="lazy"' in t and 'decoding="async"' in t for t in posters)


def test_the_profile_pane_pictures_load_lazily_but_the_head_photo_does_not() -> None:
    source = (_TEMPLATES / "panes" / "_profile.html").read_text()
    imgs = [t.split(">", 1)[0] for t in source.split("<img")[1:]]
    assert len(imgs) == 3
    head, rest = imgs[0], imgs[1:]
    assert "loading" not in head and 'decoding="async"' in head
    assert all('loading="lazy"' in t and 'decoding="async"' in t for t in rest)


def test_a_history_row_avatar_loads_lazily() -> None:
    assert _run("history_harness.js", "avatarPicture") == {
        "src": "/a/1",
        "loading": "lazy",
        "decoding": "async",
    }


def test_small_results_posters_ask_the_smallest_tmdb_size_and_leave_other_addresses_be() -> None:
    out = _run("watch_search_harness.js", "miniPictures")
    assert [i["src"] for i in out] == [
        "/api/watch/img/tmdb/w185/f.jpg",
        "/api/poster/7",
        "/api/watch/img/tmdb/w185/g.jpg",
    ]
    assert all(i["loading"] == "lazy" and i["decoding"] == "async" for i in out)


def test_the_photo_at_the_top_of_a_persons_page_decodes_off_the_main_thread_and_is_not_lazy() -> (
    None
):
    out = _run("watch_search_harness.js", "faceAttrs")
    assert out["src"].endswith("/api/watch/img/tmdb/w185/p.jpg")
    assert "loading" not in out
    assert "sharpLoading" not in out
    assert out["decoding"] == "async"


def test_a_face_drawn_anywhere_else_stays_lazy() -> None:
    assert _run("watch_search_harness.js", "faceElsewhere") == {"loading": "lazy"}


def test_an_avatar_above_the_fold_is_asked_for_eagerly_and_the_rest_stay_lazy() -> None:
    avatar = _ENV.get_template("_avatar.html").module.avatar

    assert 'loading="lazy"' not in avatar("ana", "/api/avatars/3?v=ab", 96, True)
    assert 'loading="lazy"' in avatar("ana", "/api/avatars/3?v=ab", 96)


def test_the_nav_avatar_and_the_profile_head_are_not_lazy() -> None:
    nav = (_TEMPLATES / "_nav.html").read_text()
    top = [line for line in nav.splitlines() if "profile-ava" in line and "avatar(" in line]
    assert top and all("true" in line.lower() for line in top)
    head = (_TEMPLATES / "panes" / "_profile.html").read_text()
    assert 'alt="" loading="lazy"' not in head.split('class="yo-pic"')[1].split("</button>")[0]


def test_a_shared_page_hero_is_fetched_first() -> None:
    html = _ENV.get_template("_share.html").module.pictures("/w.jpg", "/p.jpg")
    wide = next(tag for tag in html.split("<img")[1:] if "data-wide-art" in tag)
    assert 'fetchpriority="high"' in wide


def _poster_img(art: dict) -> str:
    html = _ENV.get_template("_watch_hero.html").module.pictures(art)
    return next(t for t in html.split("<img") if "watch-banner__poster" in t)


def test_the_hero_poster_offers_every_width_the_poster_route_serves_and_says_how_wide_it_is_drawn() -> (
    None
):
    tag = _poster_img({"poster_url": "/api/poster/12"})
    assert 'src="/api/poster/12"' in tag
    assert (
        'srcset="/api/poster/12?w=200 200w, /api/poster/12?w=300 300w, '
        '/api/poster/12?w=360 360w, /api/poster/12?w=480 480w, /api/poster/12?w=600 600w"'
    ) in tag
    sizes = tag.split('sizes="')[1].split('"')[0]
    assert "88px" in sizes
    # The widest drawn is the room under the bar, not the 19vw ceiling: 184px at 1280, 250 at 1920.
    assert "- 144px" in sizes and "1685px" not in sizes
    assert 'loading="lazy"' in tag and "data-broken-on-error" in tag


def test_the_hero_poster_widths_join_an_address_that_has_a_query_already() -> None:
    tag = _poster_img({"poster_url": "/api/poster/12?sig=ab"})
    assert "/api/poster/12?sig=ab&amp;w=300 300w" in tag


def test_a_hero_poster_that_is_not_ours_is_left_as_one_address() -> None:
    assert "srcset" not in _poster_img({"poster_url": "https://image.tmdb.org/t/p/w342/a.jpg"})


def test_the_blurred_fill_of_the_hero_asks_the_smallest_poster() -> None:
    html = _ENV.get_template("_watch_hero.html").module.pictures({"poster_url": "/api/poster/12"})
    fill = next(t for t in html.split("<img") if "watch-banner__bg--fill" in t)
    assert 'src="/api/poster/12?w=200"' in fill


def test_the_hero_backdrop_offers_the_art_route_s_widths_up_to_1280_across_the_viewport() -> None:
    html = _ENV.get_template("_watch_hero.html").module.pictures(
        {
            "backdrop_url": "/api/poster/1?kind=art",
            "next_backdrop_url": "/api/poster/1?kind=art&source=tmdb",
        }
    )
    art = next(t for t in html.split("<img") if "watch-banner__bg--art" in t)
    assert 'src="/api/poster/1?kind=art"' in art
    assert (
        'srcset="/api/poster/1?kind=art&amp;w=640 640w, /api/poster/1?kind=art&amp;w=960 960w, '
        '/api/poster/1?kind=art&amp;w=1280 1280w"' in art
    )
    assert 'sizes="100vw"' in art
    assert 'fetchpriority="high"' in art and "data-wide-art" in art and "data-next-src" in art
    blur = next(t for t in html.split("<img") if "mm-bg-blur" in t)
    # The same srcset as the picture, so one download serves both.
    assert 'src="/api/poster/1?kind=art"' in blur
    assert 'srcset="' + str(art).split('srcset="')[1].split('"')[0] + '"' in str(blur)
    assert 'sizes="100vw"' in blur


def test_a_hero_backdrop_that_is_not_ours_is_left_as_one_address() -> None:
    html = _ENV.get_template("_watch_hero.html").module.pictures(
        {"backdrop_url": "/api/watch/img/tmdb/w1280/a.jpg"}
    )
    assert "srcset" not in html


def test_an_up_next_thumbnail_asks_the_640_backdrop_and_the_960_only_for_dense_phones() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=True)
    env.globals["tint"] = lambda _title: "0"
    item = {"title": "Dune", "href": "/watch/movie/1", "ref": "movie-1"}
    html = str(
        env.get_template("_watch_hero.html").module.dock_item(
            {**item, "backdrop_url": "/api/poster/1?kind=art"}, 0, False
        )
    )
    pic = html.split("<img", 1)[1].split(">", 1)[0]
    assert 'src="/api/poster/1?kind=art&amp;w=640"' in pic
    assert (
        'srcset="/api/poster/1?kind=art&amp;w=640 640w, /api/poster/1?kind=art&amp;w=960 960w"'
        in pic
    )
    assert 'sizes="(max-width: 599.98px) 64vw, clamp(200px, 17vw, 280px)"' in pic


def _picked(srcset: str, slot: float, density: int) -> int:
    """The candidate a browser takes for a slot *slot* CSS pixels wide at *density*: the
    narrowest that covers it, else the widest."""
    widths = sorted(int(part.split()[-1].rstrip("w")) for part in srcset.split(","))
    return next((w for w in widths if w >= slot * density), widths[-1])


_SCREENS = {"phone": (402, 3), "tablet": (1024, 2), "laptop": (1440, 2), "desktop": (1920, 1)}


def _srcset(html: str, cls: str) -> str:
    tag = next(t for t in html.split("<img") if cls in t)
    return tag.split('srcset="')[1].split('"')[0]


def test_no_screen_fetches_more_than_the_1280_backdrop_for_the_lead() -> None:
    html = str(
        _ENV.get_template("_watch_hero.html").module.pictures(
            {"backdrop_url": "/api/poster/1?kind=art"}
        )
    )
    srcset = _srcset(html, "watch-banner__bg--art")
    picked = {name: _picked(srcset, vw, dpr) for name, (vw, dpr) in _SCREENS.items()}
    assert picked == {"phone": 1280, "tablet": 1280, "laptop": 1280, "desktop": 1280}
    # A 2x phone takes the middle width.
    assert _picked(srcset, 390, 2) == 960


def test_a_phone_fetches_no_up_next_thumbnail_wider_than_the_middle_backdrop() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=True)
    env.globals["tint"] = lambda _title: "0"
    item = {
        "title": "Dune",
        "href": "/watch/movie/1",
        "ref": "movie-1",
        "backdrop_url": "/api/poster/1?kind=art",
    }
    srcset = _srcset(
        str(env.get_template("_watch_hero.html").module.dock_item(item, 0, False)), "srcset"
    )
    phone, dpr = _SCREENS["phone"]
    assert _picked(srcset, phone * 0.64, dpr) == 960
    laptop, dpr = _SCREENS["laptop"]
    assert _picked(srcset, min(max(200, laptop * 0.17), 280), dpr) == 640


def test_only_the_up_next_thumbnails_a_phone_shows_at_once_load_before_the_lead_s_picture() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=True)
    env.globals["tint"] = lambda _title: "0"
    item = {
        "title": "Dune",
        "href": "/watch/movie/1",
        "ref": "movie-1",
        "backdrop_url": "/api/poster/1?kind=art",
    }
    lazy = [
        'loading="lazy"'
        in str(env.get_template("_watch_hero.html").module.dock_item(item, i, False))
        for i in range(4)
    ]
    assert lazy == [False, False, True, True]
