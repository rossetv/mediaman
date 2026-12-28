"""The styles and scripts a page loads as one file each, joined from static/ at startup.

A bundle holds its files in the order the pages ran them as separate tags, so the
cascade and the order scripts run in are what they were. Every script is a
function that runs itself, so joined they keep their own scope; the ``;`` between
two ends a file whose last statement has none.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import rcssmin
import rjsmin

#: Every signed-in page's styles up to the player's.
_BASE_CSS = (
    "css/_tokens.css",
    "css/_base.css",
    "css/_forms.css",
    "css/_search_field.css",
    "css/_modal.css",
    "css/_login.css",
    "css/_nav.css",
    "css/_swell.css",
    "css/_buttons.css",
    "css/_oauth.css",
    "css/_tiles.css",
    "css/_download_page.css",
    "css/_settings.css",
    "css/_settings_pg.css",
    "css/_settings_pg_panels.css",
    "css/_settings_ai.css",
    "css/_settings_ai_options.css",
    "css/_setup_checklist.css",
    "css/_profile.css",
    "css/_history.css",
    "css/_profile_plex.css",
    "css/_profile_picture.css",
    "css/_passkey.css",
    "css/_ui_feedback.css",
    "css/_watch.css",
    "css/_you.css",
    "css/_panel_parts.css",
    "css/_dl_panel.css",
    "css/_dl_copies.css",
    "css/_on_fire.css",
)
#: The remote and the Play on sheet borrow the player's controls, so its sheet comes with them.
_SIGNED_IN_CSS = ("css/_player.css", "css/_tv_remote.css", "css/_play_on.css")

_BASE_JS = (
    "js/core/reach.js",
    "js/core/api.js",
    "js/core/dom.js",
    "js/core/modal.js",
    "js/core/swell.js",
    "js/modal-a11y.js",
    "js/ui-feedback.js",
    "js/downloading.js",
    "js/core/passkey.js",
    "js/core/reauth.js",
    "js/downloads/say.js",
    "js/downloads/move.js",
    "js/downloads/list.js",
    "js/downloads/act.js",
    "js/downloads/panel.js",
    "js/downloads/copies.js",
    "js/nav.js",
    "js/downloads/chip.js",
    "js/on-fire.js",
    "js/ai-budget.js",
    "js/broken-poster.js",
)
#: The panes over Watch and the downloads the nav's chip opens, which no signed-out page draws.
_SIGNED_IN_ONLY = {
    "css/_you.css",
    "css/_panel_parts.css",
    "css/_search_field.css",
    "css/_modal.css",
    "css/_tiles.css",
    "css/_settings.css",
    "css/_settings_pg.css",
    "css/_settings_pg_panels.css",
    "css/_settings_ai.css",
    "css/_settings_ai_options.css",
    "css/_setup_checklist.css",
    "css/_profile.css",
    "css/_history.css",
    "css/_profile_plex.css",
    "css/_profile_picture.css",
    "css/_dl_panel.css",
    "css/_dl_copies.css",
    "css/_on_fire.css",
    "js/downloading.js",
    "js/core/reauth.js",
    "js/downloads/say.js",
    "js/downloads/move.js",
    "js/downloads/list.js",
    "js/downloads/act.js",
    "js/downloads/panel.js",
    "js/downloads/copies.js",
    "js/downloads/chip.js",
    "js/on-fire.js",
    "js/ai-budget.js",
}


def _signed_out(files: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(f for f in files if f not in _SIGNED_IN_ONLY)


#: The Cast sender reads MM.playOn as it loads, and the remote takes the sender as it finds it.
_PLAY_ON_JS = ("js/watch/another-copy.js", "js/watch/play-on.js")
_REMOTE_JS = ("js/watch/tracks.js", "js/tv-remote.js")

#: A title's own page: what both roles load, the admin's card apart.
_TITLE_CSS = ("css/_title_go.css", "css/_title_seasons.css", "css/_title_sheet.css")
_TITLE_JS = (
    "js/title/words.js",
    "js/title/now.js",
    "js/title/go.js",
    "js/title/seasons.js",
    "js/title/episodes.js",
    "js/title/sheet.js",
    "js/title/more.js",
)

_WATCH_CSS = (
    "css/_watch_browse.css",
    "css/_watch_lead.css",
    "css/_watch_making.css",
    "css/_watch_search.css",
    "css/_watch_ask.css",
    "css/_watch_grid.css",
    "css/_watch_asked.css",
    "css/_watch_downloading.css",
    "css/_watch_explore.css",
    "css/_ratings.css",
    "css/_watch_cards.css",
    "css/_watch_detail.css",
    "css/_watch_cast.css",
    "css/_watch_collection.css",
    "css/_watch_preview.css",
    *_TITLE_CSS,
    "css/_watch_next.css",
)
_WATCH_JS = (
    "js/watch/core.js",
    "js/watch/address.js",
    "js/watch/you.js",
    "js/panel/parts.js",
    "js/panel/controls.js",
    "js/panel/save.js",
    "js/panel/offline.js",
    "js/watch/keep.js",
    "js/ratings.js",
    "js/watch/card-tools.js",
    "js/watch/marks.js",
    "js/watch/search.js",
    "js/watch/ask.js",
    "js/watch/tonight.js",
    "js/watch/rows-load.js",
    "js/watch/making.js",
    "js/watch/grid.js",
    "js/watch/expand.js",
    "js/watch/spotlight.js",
    "js/watch/browse.js",
    "js/watch/top-picks.js",
    "js/watch/lead.js",
    "js/watch/library.js",
    "js/watch/downloading.js",
    "js/watch/asked.js",
    "js/watch/cast.js",
    "js/watch/collection.js",
    "js/watch/airplay.js",
    "js/watch/languages.js",
    *_TITLE_JS,
    "js/watch/detail.js",
    "js/watch/carry.js",
    "js/watch/hover-play.js",
    "js/watch/preview.js",
)
_WATCH_ADMIN_JS = (
    "js/watch/admin.js",
    "js/core/quality-words.js",
    "js/title/manage.js",
    "js/watch/space.js",
)
_WATCH_LAST_JS = (
    "js/watch/explore.js",
    "js/watch/watchnext.js",
    "js/watch.js",
    "js/watch/behind.js",
    "js/watch-rows.js",
)

#: Each bundle's files under static/, by the name it is served at under /static/bundle/.
BUNDLES: dict[str, tuple[str, ...]] = {
    "site.css": (*_signed_out(_BASE_CSS), "css/_utilities.css"),
    "app.css": (*_BASE_CSS, *_SIGNED_IN_CSS, "css/_utilities.css"),
    "site.js": _signed_out(_BASE_JS),
    "app.js": (*_BASE_JS, *_PLAY_ON_JS, *_REMOTE_JS),
    "app-cast.js": (*_BASE_JS, *_PLAY_ON_JS, "js/watch/cast-sender.js", *_REMOTE_JS),
    "watch.css": _WATCH_CSS,
    "watch-admin.css": (
        "css/_watch_list.css",
        "css/_watch_space.css",
    ),
    # An admin loads watch-admin.js between the two, so both roles share the rest.
    "watch.js": _WATCH_JS,
    "watch-admin.js": _WATCH_ADMIN_JS,
    "watch-start.js": _WATCH_LAST_JS,
    # The first-time setup page's own, over site.js: ui.js goes before the parts that register with it.
    "setup.js": (
        "js/core/reauth.js",
        "js/password-form.js",
        # What the parts say of downloading, and how they save it, is Downloading's own.
        "js/downloads/say.js",
        "js/settings/downloading/words.js",
        "js/settings/downloading/connect.js",
        "js/setup/state.js",
        "js/setup/ui.js",
        "js/setup/plex.js",
        "js/setup/tmdb.js",
        "js/setup/library.js",
        "js/setup/nzbget.js",
        "js/setup/indexer.js",
        "js/setup/title.js",
        "js/setup/door.js",
        "js/setup/leave.js",
        "js/setup/page.js",
    ),
    # Only a page that asks for an email loads it; saving one may need the password again.
    "email-prompt.js": ("js/core/reauth.js", "js/email-prompt.js"),
    "tv.css": (
        "css/tv.css",
        "css/tv-app.css",
        "css/tv-rows.css",
        "css/tv-title.css",
        "css/tv-search.css",
        "css/tv-people.css",
    ),
    "tv.js": (
        "js/core/reach.js",
        "js/core/qr.js",
        "js/tv.js",
        "js/tv/api.js",
        "js/tv/focus.js",
        "js/tv/shell.js",
        "js/tv/rows.js",
        "js/tv/home.js",
        "js/downloads/say.js",
        "js/title/words.js",
        "js/tv/title.js",
        "js/tv/person.js",
        "js/tv/search.js",
        "js/tv/keyboard.js",
        "js/tv/tracks.js",
        "js/tv/adapt.js",
        "js/tv/people.js",
        "js/tv/settings.js",
    ),
}


def build_bundles(static_dir: Path) -> dict[str, bytes]:
    """Each bundle's text as its files hold it now, by its path under /static."""
    built = {}
    for name, files in BUNDLES.items():
        between = b"\n;\n" if name.endswith(".js") else b"\n"
        built[f"bundle/{name}"] = between.join((static_dir / f).read_bytes() for f in files)
    return built


# Keyed by a digest of the text, not the text, so the raw bundles are not kept alive.
_minified: dict[tuple[str, bytes], bytes] = {}


def minify(name: str, body: bytes) -> bytes:
    """*body* of the bundle *name* with its comments and the spaces it can do without taken out.

    Kept, since every app made in one process joins the same text.
    """
    key = (name, hashlib.sha256(body).digest())
    if key not in _minified:
        _minified[key] = rjsmin.jsmin(body) if name.endswith(".js") else rcssmin.cssmin(body)
    return _minified[key]


_FIRST_SHEET = re.compile(rb'<link rel="stylesheet" href="(/static/[^"]+)"')
_FIRST_SCRIPT = re.compile(rb'<script src="(/static/[^"]+)"')


def preload_link(page: bytes) -> str:
    """A ``Link`` header value preloading the first stylesheet and script *page* names, or ""."""
    links = []
    for pattern, kind in ((_FIRST_SHEET, "style"), (_FIRST_SCRIPT, "script")):
        found = pattern.search(page)
        if found:
            links.append(f"<{found[1].decode()}>; rel=preload; as={kind}")
    return ", ".join(links)
