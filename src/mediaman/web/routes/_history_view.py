"""What Activity says about one audit event: a short summary and every detail.

Pure functions over the stored columns. The list line carries only the summary;
the full detail list sits behind the row and is the one place a person, an
address or the stored text appears. Secrets never appear in either: the keys
that hold them are dropped or hidden, and free text is cleaned before it is
cut to length.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, tzinfo

from mediaman.domain.eviction.line import GB
from mediaman.shared.audit import UNSIGNED_ACTIONS
from mediaman.shared.evicted import FOR_NEW_DETAIL, GONE_DETAIL
from mediaman.shared.format import format_bytes
from mediaman.shared.time import parse_iso_utc
from mediaman.web.history_text import (
    DISK_PREFIX,
    EVICTED_ACTIONS,
    EVICTION_DISK_ACTIONS,
    HIDDEN,
    LIBRARY_ACTIONS,
    SECRET_KEY_RE,
    UPGRADE_ID,
    hide_emails,
    nameless,
    redact_text,
    scrub_control,
)
from mediaman.web.repository.activity import Outcome
from mediaman.web.repository.history import (
    _SITTING_DAYS,
    FROM_COMMAND_LINE,
    EvictedFacts,
    OwnPlace,
    Play,
    PlayPart,
    RecordedFacts,
    Who,
    latest_moment,
)

NOT_RECORDED = "Not recorded"
# Only a runaway value is cut: the details are where the whole event is read.
_VALUE_MAX = 20_000

# What the security-event writer strips from its free-form fields.
_WRITER_STRIPPED = str.maketrans("", "", "\r\n\0")

_SPACE_LABELS = {"evicted": "Freed", "evicted_trial": "Would free"}
# No disk is named: whoever sees the line need not know which holds what.
_DISK_GONE_WORDS = "Its disk counted as gone"
_DROPPED_KEYS = frozenset({"ua_hash"})
_LEGACY_BODY_RE = re.compile(r"^actor=(.+?) ip=(\S+)(?: (.*))?$", re.S)
_KEPT_RE = re.compile(r"Kept (?:for [\w ]+?|forever)(?= by| \(|;|$)")
_ADDED_RE = re.compile(r"Added (?:(?:film|show) '.*' by |'.*' to (?:Radarr|Sonarr))")


_ASKED_ACTIONS = ("downloaded", "re_downloaded", "download_cancelled")
#: What a request, or its cancel, of one season is recorded under.
_SEASON_ID = re.compile(r"(?:tmdb|tvdb):\d+:s(\d+)")


@dataclass(frozen=True, slots=True)
class EventView:
    summary: str
    actor: str | None
    ip: str | None
    fields: list[dict[str, object]]


@dataclass(frozen=True, slots=True)
class EvictionFacts:
    """What is told of an eviction, or of a title downloaded again, beside what the event holds."""

    disk: str = ""
    last_watched: str = ""
    copy: str = ""
    #: When the title downloaded again was evicted, as the event's moment.
    evicted_at: str = ""
    #: How much room was short, as "41 GB".
    need: str = ""
    #: Free space around the eviction, as "20 GB free before, 31 GB after".
    free: str = ""
    #: The room kept free on the disk then, in GB; None where it was not recorded.
    keep_free_gb: int | None = None
    #: On a stop, the title whose eviction freed no space.
    evicted_title: str = ""


def _day(moment: str, zone: tzinfo, with_year: bool = True) -> str:
    """The day of *moment* in *zone*, as "9 December" or "9 Dec 2026"; empty when it is no
    moment."""
    try:
        at = datetime.fromisoformat(moment)
    except ValueError:
        return ""
    at = (at.replace(tzinfo=UTC) if at.tzinfo is None else at).astimezone(zone)
    return f"{at.day}\u00a0{at:%b %Y}" if with_year else f"{at.day}\u00a0{at:%B}"


def _size(size: int) -> str:
    return format_bytes(size).replace(".0 ", " ")


def eviction_facts(
    raw: EvictedFacts | None,
    disk: str,
    recorded: RecordedFacts | None = None,
    place: OwnPlace | None = None,
    zone: tzinfo = UTC,
) -> EvictionFacts:
    """What the records hold of an evicted title, or of a download that waits, in words.

    *recorded* is what the evictor wrote with the event; *place* is where the person reading
    had got to in the title, told only when no later watch of it is known. Days are told in
    *zone*.
    """
    raw = raw or EvictedFacts()
    recorded = recorded or RecordedFacts()
    watched = "Never" if raw.never_watched else ""
    last = latest_moment(raw.last_watched, place.others_at if place else None)
    if place and latest_moment(last, place.watched_at) == place.watched_at:
        minutes = _plural(place.minutes_in, "minute", "minutes")
        watched = f"{_day(place.watched_at, zone)}, by you ({minutes} in)"
    elif last:
        watched = _day(last, zone)
    before, after = recorded.free_before_bytes, recorded.free_after_bytes
    free = ""
    if before is not None and after is not None:
        free = f"{_size(before)} free before, {_size(after)} after"
    copy = ""
    if raw.copy_found is not None and raw.copy_checked:
        day = _day(raw.copy_checked, zone).rpartition(" ")[0]
        copy = (
            f"Yes: a copy was found on {day}"
            if raw.copy_found
            else f"No: no copy was found on {day}"
        )
    return EvictionFacts(
        disk=_clean_text(recorded.disk_key) if recorded.disk_key else disk,
        last_watched=watched,
        copy=copy,
        need=_size(recorded.need_bytes) if recorded.need_bytes else "",
        free=free,
        keep_free_gb=(
            recorded.keep_free_bytes // GB if recorded.keep_free_bytes is not None else None
        ),
        evicted_title=_clean_text(recorded.evicted_title) if recorded.evicted_title else "",
    )


def _clip(text: str) -> str:
    if len(text) <= _VALUE_MAX:
        return text
    return f"{text[:_VALUE_MAX]}… ({len(text) - _VALUE_MAX:,} more characters)"


def _clean(value: object, key: str = "") -> object:
    """Copy of a decoded JSON value with credentials hidden and ``ua_hash`` gone."""
    if key and SECRET_KEY_RE.search(key):
        return HIDDEN
    if isinstance(value, dict):
        return {k: _clean(v, str(k)) for k, v in value.items() if k not in _DROPPED_KEYS}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, str):
        return redact_text(scrub_control(value))
    return value


def split_security_body(detail: str, actor: str | None) -> tuple[str | None, str | None, str]:
    """Return (actor, ip, rest) from a security row's stored text.

    The writer puts ``actor=<actor> ip=<ip>`` first. When the actor column is known its exact
    prefix is stripped, so a typed name that itself contains ``ip=`` cannot pass for the address.
    """
    if actor is not None:
        prefix = f"actor={(actor or '-').translate(_WRITER_STRIPPED)} ip="
        if detail.startswith(prefix):
            ip, _, rest = detail[len(prefix) :].partition(" ")
            return actor, None if ip == "-" else ip, rest
    m = _LEGACY_BODY_RE.match(detail)
    if not m:
        return actor, None, detail
    who, ip, rest = m.groups()
    if actor is None and who != "-":
        actor = who
    return actor, None if ip == "-" else ip, rest or ""


def _decode_body(rest: str) -> dict[str, object] | None:
    if not rest.startswith("{"):
        return None
    try:
        decoded = json.loads(rest)
    except ValueError:
        return None
    return decoded if isinstance(decoded, dict) else None


def _plural(n: object, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _security_summary(event: str, body: dict[str, object] | None, actor: str | None) -> str:
    """A few words that say more than the label does, never an address or typed text."""
    if not body:
        return ""
    name = body.get("new_username") or body.get("target_username")
    keys = body.get("keys")
    count = body.get("synced", body.get("sent_to", body.get("count", body.get("revoked"))))
    if event == "user.created" and name:
        return f"{name} ({body['role']})" if body.get("role") else str(name)
    if event == "user.deleted" and name:
        return str(name)
    if event == "plex.unlinked" and body.get("user") and body["user"] != actor:
        return str(body["user"])
    named = (
        "user.email_updated",
        "user.password_reset",
        "user.sign_in_reset",
        "user.signed_out",
        "user.asking",
    )
    if event in named and name:
        return str(name)
    if event == "user.role_changed" and name:
        return f"{name} is now {body.get('role')}"
    device = body.get("device")
    if event == "mcp.play" and isinstance(device, str):
        title = body.get("title")
        return f"{title} on {device}" if isinstance(title, str) else f"on {device}"
    if event.startswith("tv.app.") and isinstance(device, str):
        title = body.get("title")
        if event == "tv.app.viewer" or not isinstance(title, str):
            return f"on {device}"
        return f"{title} from {device}"
    if event.startswith("settings.write") and isinstance(keys, list):
        return _plural(len(keys), "setting", "settings")
    if not isinstance(count, int):
        return ""
    if event == "library.sync":
        return _plural(count, "item", "items")
    if event == "newsletter.sent":
        return f"{count} sent"
    if event == "scan.cleared":
        return f"{count} cleared"
    if event == "session.revoke_all":
        return _plural(count, "session", "sessions") + " ended"
    return ""


def _clean_text(text: str) -> str:
    return hide_emails(redact_text(scrub_control(text))).strip()


def _disk_of(media_item_id: str) -> str:
    return (
        _clean_text(media_item_id[len(DISK_PREFIX) :])
        if media_item_id.startswith(DISK_PREFIX)
        else ""
    )


def is_disk_level(media_item_id: str) -> bool:
    """Whether an event is of a disk or of the upgrade, not of a title."""
    return media_item_id.startswith(DISK_PREFIX) or media_item_id == UPGRADE_ID


def _kept_free(gb: int | None, disk: str) -> str:
    return f"{gb} GB on {disk}" if gb else disk


def _room_for(detail: str, keep_free_gb: int | None) -> tuple[str, str]:
    """What the room was for, as ("To make room for X" | "To keep 20 GB free on D", the value)."""
    if detail == FOR_NEW_DETAIL:
        return "To keep room for new titles", "new titles"
    kind, _, name = detail.partition(":")
    name = _clean_text(name)
    if not name:
        return "", ""
    if kind == "for":
        return f"To make room for {name}", name
    if kind == "emptying":
        return f"To empty {name}", name
    if kind == "keep_free":
        words = f"To keep {keep_free_gb} GB free on" if keep_free_gb else "To keep space free on"
        return f"{words} {name}", _kept_free(keep_free_gb, name)
    return "", ""


def eviction_object(action: str, media_item_id: str, detail: str) -> str:
    """What an event of a disk or of the upgrade acts on, as its line names it; empty for others."""
    if action == "deletions_called_off":
        count = detail.strip()
        if not count.isdecimal():
            return "scheduled deletions"
        return _plural(int(count), "scheduled deletion", "scheduled deletions")
    if action not in EVICTION_DISK_ACTIONS:
        return ""
    disk = _disk_of(media_item_id)
    if action == "eviction_allowed":
        size = detail.partition(":")[2]
        return f"{format_bytes(int(size))} more" if size.isdecimal() else "more"
    if action in ("eviction_waiting", "room_asked") and detail.startswith("for:"):
        return _clean_text(detail[4:])
    return disk


def _eviction_summary(
    action: str,
    media_item_id: str,
    detail: str,
    space_impact: str,
    keep_free_gb: int | None,
    disk: str = "",
    need: str = "",
    evicted_title: str = "",
) -> str:
    """The line under an eviction's own: what the room was for, or why a disk stopped or waits."""
    why, _ = _room_for(detail, keep_free_gb)
    why = why.replace(" · ", _DOT).replace(" GB ", "\u00a0GB ")
    if action == "evicted" and detail == GONE_DETAIL:
        return _DISK_GONE_WORDS
    if action in EVICTED_ACTIONS:
        size = space_impact.replace(".0 ", " ").replace(" ", "\u00a0")
        freed = f"{size} {'freed' if action == 'evicted' else 'would be freed'}"
        on_disk = f"on {disk}" if disk and detail.startswith("for:") else ""
        line = _DOT.join(p for p in (why, freed if space_impact else "") if p)
        return f"{line} {on_disk}".strip()
    if action == "deletions_called_off":
        return "Titles are now evicted only when a disk needs the room"
    if action == "eviction_resumed":
        if detail == "trusted":
            return "The disk can be read again, so eviction goes on there"
        if detail == "space_back":
            return "The space of what was evicted is back, so eviction goes on there"
        return "Eviction goes on there from the next pass"
    if action == "eviction_stopped":
        return {
            "no_rise": f"Free space did not rise after {(evicted_title or 'a title').replace(' · ', _DOT)} was evicted; something else may have used it",
            "untrusted": "The disk could not be trusted, so nothing more is evicted from it",
        }.get(detail, "")
    if action == "room_asked":
        return ""
    waits = "waits until tomorrow, or until an admin allows more"
    for_title = detail.startswith("for:")
    room = f"{keep_free_gb} GB" if keep_free_gb else "space"
    if need and action in ("eviction_waiting", "eviction_limit"):
        why = (
            "more than can be evicted there"
            if action == "eviction_waiting"
            else "more than was left of that day’s limit there"
        )
        return f"Needs {need} on {_disk_of(media_item_id)}, {why}"
    if action == "eviction_waiting":
        if for_title:
            return f"Not enough can be evicted on {_disk_of(media_item_id)} to make room for it"
        return f"Not enough can be evicted there to keep {room} free"
    if action == "eviction_limit":
        what = f"Making room for {_clean_text(detail[4:])}" if for_title else f"Keeping {room} free"
        return f"{what} {waits}"
    return ""


#: Every event of an eviction, whose details are said in words and carry no numbers of their own.
EVICTION_ACTIONS = (*EVICTED_ACTIONS, *EVICTION_DISK_ACTIONS, "deletions_called_off")

_EVENT_WORDS = {
    "eviction_stopped": "Stopped evicting",
    "eviction_waiting": "Waiting for space",
    "eviction_limit": "Today’s limit reached",
    "eviction_allowed": "Daily limit raised",
    "room_asked": "Titles to be removed",
    "eviction_resumed": "Disk to be checked again",
    "deletions_called_off": "Schedule called off",
}


def _event_words(action: str, detail: str, action_label: str) -> str:
    """The Event line of an eviction event, as the details say it."""
    if action == "evicted" and detail == GONE_DETAIL:
        return _DISK_GONE_WORDS
    if action in EVICTED_ACTIONS:
        lead = "Evicted" if action == "evicted" else "Would be evicted"
        if detail == FOR_NEW_DETAIL:
            return f"{lead} to keep room for new titles"
        return f"{lead} to make room" if detail.startswith("for:") else f"{lead} to keep space free"
    if action == "eviction_resumed" and detail == "trusted":
        return "Disk can be read again"
    if action == "eviction_resumed" and detail == "space_back":
        return "Eviction goes on"
    return _EVENT_WORDS.get(action) or action_label[:1].upper() + action_label[1:]


def _eviction_fields(
    action: str,
    media_item_id: str,
    detail: str,
    keep_free_gb: int | None,
    facts: EvictionFacts | None,
) -> list[dict[str, object]]:
    """The details an eviction event says in words, in place of its stored text."""
    fields: list[dict[str, object]] = []
    if (disk := _disk_of(media_item_id)) and action != "room_asked":
        fields.append(_field("disk", "Disk", disk))
    if action in EVICTED_ACTIONS or action in ("eviction_waiting", "eviction_limit", "room_asked"):
        _, value = _room_for(detail, keep_free_gb)
        if facts and facts.disk and detail.startswith("for:"):
            value += f", {facts.need} on {facts.disk}" if facts.need else f" on {facts.disk}"
        label = "Kept free" if detail.startswith("keep_free:") else "Room for"
        if detail.startswith("emptying:"):
            label = "To empty"
        if action == "evicted" and label == "Room for":
            label = "Room was for"
        if detail != GONE_DETAIL:
            fields.append(_field("room", label, value))
        if facts and facts.need and action not in EVICTED_ACTIONS:
            fields.append(_field("need", "Needs", f"{facts.need} on {_disk_of(media_item_id)}"))
        if facts and facts.last_watched:
            fields.append(_field("watched", "Last watched by anyone", facts.last_watched))
        if facts and facts.copy:
            fields.append(_field("copy", "Can be downloaded again", facts.copy))
    elif action == "eviction_stopped":
        fields.append(
            _field(
                "why",
                "Why",
                _eviction_summary(
                    action,
                    media_item_id,
                    detail,
                    "",
                    None,
                    evicted_title=facts.evicted_title if facts else "",
                ),
            )
        )
        if detail == "no_rise":
            fields.append(_field("until", "Until", "An admin checks the disk again"))
    elif action == "eviction_allowed":
        fields.append(
            _field("allowed", "Allowed", eviction_object(action, media_item_id, detail) + " today")
        )
    elif action == "deletions_called_off":
        count = detail.strip()
        fields.append(
            _field(
                "titles", "Titles", f"{count}, none of them deleted" if count.isdecimal() else ""
            )
        )
    return fields


def _media_summary(
    action: str,
    detail: str,
    space_impact: str,
    media_item_id: str = "",
    keep_free_gb: int | None = None,
    facts: EvictionFacts | None = None,
    zone: tzinfo = UTC,
) -> str:
    if action in EVICTION_ACTIONS:
        disk, need = (facts.disk, facts.need) if facts else ("", "")
        return _eviction_summary(
            action,
            media_item_id,
            detail,
            space_impact,
            keep_free_gb,
            disk,
            need,
            facts.evicted_title if facts else "",
        )
    if action == "re_downloaded" and facts and facts.evicted_at:
        return f"It was evicted on {_day(facts.evicted_at, zone, False)}"
    if action in LIBRARY_ACTIONS:
        reason = detail.rpartition("was not scanned: ")[2].rpartition("was scanned anyway: ")[2]
        if reason.startswith("its disk limit"):
            return "Check its disk limit in Settings"
        return reason[:1].upper() + reason[1:]
    if action == "plex_match_mended":
        return _clean_text(detail)
    if action == "copy_chosen":
        return _clean_text(detail.partition("': ")[2].removesuffix("."))
    if action == "copy_given_up":
        # The stored text ends in the reason, after the release's name.
        return _clean_text(detail.rstrip(".").rpartition(". ")[2])
    if action in _ASKED_ACTIONS and (season := _SEASON_ID.fullmatch(media_item_id)):
        return f"Season {season[1]}" if int(season[1]) else "Specials"
    if space_impact:
        return space_impact
    if kept := _KEPT_RE.match(detail):
        return kept.group(0)
    if _ADDED_RE.match(detail):
        return "Added to downloads"
    return ""


def _space_said(space_impact: str, facts: EvictionFacts | None) -> str:
    size = space_impact.replace(".0 ", " ")
    return f"{size} ({facts.free})" if size and facts and facts.free else size


def _time_field(created_at: str, label: str = "When", key: str = "when") -> dict[str, object]:
    """A moment's line; ``at`` is for the browser to show it in its own zone."""
    try:
        moment = datetime.fromisoformat(created_at)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        utc = moment.astimezone(UTC)
    except (ValueError, OverflowError):
        return _field(key, label, created_at)
    return _field(key, label, utc.strftime("%Y-%m-%d %H:%M:%S UTC")) | {
        "at": utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    }


def _field(key: str, label: str, value: str) -> dict[str, object]:
    """One line of the details; *key* is fixed, so nothing has to go by the label's words."""
    text = _clip(nameless(scrub_control(value)))
    return {"key": key, "label": nameless(label), "value": text or NOT_RECORDED, "empty": not text}


# The lines of a security event's own keys, where the key alone does not read well.
_KEY_LABELS = {
    "already_deleting": "Already being deleted",
    "arr_id": "Number in the other app",
    "dl_id": "Download",
    "expires_in_seconds": "Ends after",
    "force_rotation": "Must change password",
    "had_lock": "Was locked out",
    "id": "Number",
    "keys": "Settings",
    "new_username": "New user",
    "rejected": "Refused",
    "revoked": "Sessions ended",
    "run_id": "Scan number",
    "searching_for_seconds": "Searched for",
    "sent_to": "Sent to",
    "synced": "Titles synced",
    "target_id": "User number",
    "target_username": "User",
    "window_seconds": "Lasts",
}
_VALUE_WORDS = {
    "bad_credentials": "Wrong name or password",
    "slowed_password_not_read": (
        "Too many wrong passwords for this name lately, so this try had to wait its turn;"
        " its password was not read"
    ),
    "wrong_old_password": "The current password was wrong",
    "server_changed": "Another Plex server was set",
    "moved": "Linked to another person instead",
    "self": "Unlinked by the person",
    "admin": "Unlinked by an admin",
}
_CODE_RE = re.compile(r"[a-z0-9]+(?:_[a-z0-9]+)+")
_NAME_KEYS = frozenset({"username", "new_username", "target_username", "user", "device", "email"})


def _words(code: str) -> str:
    return code.replace("_", " ").replace(".", " ").strip().capitalize()


def _plain(key: str, value: object) -> str:
    """A stored value as a person would say it."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, int | float):
        if key.endswith("_seconds") and 0 < value < 10**9:
            return _duration(value) if value >= 60 else f"{value:g} s"
        return str(value)
    if isinstance(value, list):
        return ", ".join(_plain(key, v) for v in value)
    if isinstance(value, dict):
        return "; ".join(f"{_key_label(str(k))}: {_plain(str(k), v)}" for k, v in value.items())
    text = str(value)
    if key in _NAME_KEYS or key.endswith("id"):
        return text
    if key == "reason" and text in _VALUE_WORDS:
        return _VALUE_WORDS[text]
    if key in ("role", "service", "kind") or _CODE_RE.fullmatch(text):
        return _words(text)
    return text


def _key_label(key: str) -> str:
    return _KEY_LABELS.get(key) or _words(key.removesuffix("_seconds"))


def _body_field(key: str, value: object) -> dict[str, object]:
    if isinstance(value, str) and re.match(r"\d{4}-\d\d-\d\dT\d\d:", value):
        return _time_field(value, _key_label(key), "detail")
    return _field("detail", _key_label(key), _plain(key, value))


def _who_field(event: str, who: str | None, unsigned: bool) -> dict[str, object]:
    if event == "login.failed":
        return _field("who", "Name tried", who or "")
    if event in ("subscriber.opted_out", "subscriber.opted_in"):
        return _field("who", "Subscriber", who or "")
    if unsigned:
        return _field("who", "Who", "The command line")
    if event == "deletions_called_off" and not who:
        return _field("who", "Who", "mediaman, at the upgrade")
    return _field("who", "Who", who or "mediaman, by itself")


def describe(
    *,
    event_id: int,
    action: str,
    action_label: str,
    detail: str | None,
    actor: str | None,
    created_at: str,
    is_security: bool,
    title: str,
    media_item_id: str,
    plex_rating_key: str | None,
    space_impact: str,
    keep_free_gb: int | None = None,
    facts: EvictionFacts | None = None,
    zone: tzinfo = UTC,
) -> EventView:
    """Build the summary and the full ordered detail list for one event; days in it are told in
    *zone*."""
    stored = scrub_control(detail)
    event = action[4:] if is_security else action
    who: str | None = actor or None
    ip: str | None = None
    body: dict[str, object] | None = None
    rest = stored
    if is_security:
        who, ip, rest = split_security_body(stored, actor)
        who = who or None
        body = _decode_body(rest)

    unsigned = action in UNSIGNED_ACTIONS or (action, actor) in FROM_COMMAND_LINE
    of_disk = not is_security and is_disk_level(media_item_id)
    evicting = not is_security and action in EVICTION_ACTIONS
    pressed = action == "evicted" and who is not None
    if pressed and facts:
        # A person had it removed for a title, wherever that was.
        facts = replace(facts, disk="")
    fields = [
        _who_field(event, who, unsigned),
        _time_field(created_at),
        _field(
            "event",
            "Event",
            "Removed to make room"
            if pressed
            else _event_words(action, stored, action_label)
            if evicting
            else action_label[:1].upper() + action_label[1:],
        ),
    ]
    if is_security:
        fields.append(_field("address", "Address", ip or ""))
    elif not of_disk:
        fields += [
            _field("title", "Title", title if title != "Unknown" else ""),
            _field(
                "space",
                _SPACE_LABELS.get(action, "Space freed"),
                _space_said(space_impact, facts) if evicting else space_impact,
            ),
        ]
    if body is not None:
        cleaned = _clean(body)
        assert isinstance(cleaned, dict)
        fields += [_body_field(str(k), v) for k, v in cleaned.items()]
        head = redact_text(stored[: len(stored) - len(rest)])
        record = _clip(head + json.dumps(cleaned, separators=(",", ":")))
    else:
        record = _clip(redact_text(stored))
        said = (
            _eviction_fields(action, media_item_id, rest, keep_free_gb, facts) if evicting else []
        )
        fields += said or [_field("detail", "Details", redact_text(rest))]
    if not is_security and not evicting:
        fields += [
            _field("media_id", "Library number", media_item_id),
            _field("plex_key", "Plex number", plex_rating_key or ""),
        ]
        if facts and facts.evicted_at:
            fields.append(_time_field(facts.evicted_at, "Evicted", "evicted"))
    if not evicting:
        fields.append(_field("id", "Event number", str(event_id)))
    fields.append(_field("code", "Recorded as", action))
    if is_security:
        # Any other event's text is its "Details".
        fields.append(
            {
                "key": "record",
                "label": "Stored record",
                "value": nameless(record) or NOT_RECORDED,
                "empty": not record,
            }
        )

    if is_security:
        summary = hide_emails(_security_summary(event, body, who))
    else:
        summary = _media_summary(
            action, stored, space_impact, media_item_id, keep_free_gb, facts, zone
        )
    return EventView(summary=nameless(summary), actor=who, ip=ip, fields=fields)


# What a person who is no admin reads of their own events. The stored text is not among it:
# it can hold other people's names, addresses and settings.
_OWN_FIELDS = ("when", "event", "address", "title", "space", "id")
_OWN_KEYS = (
    "id",
    "action",
    "action_label",
    "space_impact",
    "space_bytes",
    "media_type",
    "tmdb_id",
    "tvdb_id",
    "created_at",
    "is_security",
)
# Their words name what was played or asked for, which the person picked themselves.
_OWN_TITLED = ("sec:tv.app.play", "sec:tv.app.request", "sec:mcp.play")


def own_item(item: dict[str, object], username: str) -> dict[str, object]:
    """*item*, the admin's reading of an event of *username*'s, as they may read it themselves.

    The keys are the same, so one template draws both.
    """
    title = item["line_title"]
    stored = item["fields"]
    assert isinstance(stored, list)
    fields = [_field("who", "Who", username)]
    for field in stored:
        if field["key"] == "title":
            fields.append(_field("title", "Title", str(title) if title != "Unknown" else ""))
        elif field["key"] in _OWN_FIELDS or (
            item["action"] in _OWN_TITLED and (field["key"], field["label"]) == ("detail", "Title")
        ):
            fields.append(field)
    security = bool(item["is_security"])
    return {k: item[k] for k in _OWN_KEYS} | {
        "media_item_id": "",
        "plex_rating_key": item["plex_rating_key"],
        "title": title,
        "line_title": title,
        "detail": "",
        "summary": "" if security or item["action"] in LIBRARY_ACTIONS else item["summary"],
        "actor": username,
        "ip": item["ip"] if security else None,
        "fields": fields,
    }


_DOT = "\u00a0·\u00a0"


def _place(part: PlayPart) -> str:
    season = f"S{part.season_number}" if part.season_number is not None else ""
    return season + (f"E{part.episode_number}" if part.episode_number is not None else "")


def _part_label(part: PlayPart) -> str:
    return _DOT.join(p for p in (_place(part), part.title and scrub_control(part.title)) if p)


def _episode_range(parts: Sequence[PlayPart]) -> str:
    """The episodes of one season in a row, as "S1E2 to E4"; empty when they are not that."""
    numbers = sorted({p.episode_number for p in parts if p.episode_number is not None})
    seasons = {p.season_number for p in parts}
    in_a_row = numbers and numbers[-1] - numbers[0] == len(numbers) - 1 == len(parts) - 1
    if len(numbers) < 2 or not in_a_row or len(seasons) > 1 or None in seasons:
        return ""
    return f"S{seasons.pop()}E{numbers[0]} to E{numbers[-1]}"


def _duration(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    hours, rest = divmod(minutes, 60)
    return " ".join(p for p in (f"{hours} h" if hours else "", f"{rest} min" if rest else "") if p)


def _latest_sitting(play: Play, now: datetime | None) -> bool:
    """Whether no later sitting can have begun by *now*: one begins only after a gap."""
    ended = parse_iso_utc(play.created_at)
    return now is not None and ended is not None and now - ended <= timedelta(days=_SITTING_DAYS)


def play_item(
    play: Play, playing: Collection[tuple[str, str]] = frozenset(), now: datetime | None = None
) -> dict[str, object]:
    """A sitting in the shape of an event's item.

    One whose person plays its last film or episode now, by user and rating key in *playing*,
    has not stopped, if it is that person's latest sitting with the title at *now*.
    """
    title = scrub_control(play.title)
    label = "finished" if play.finished else "started"
    parts = play.parts if play.media_type == "tv" else ()
    episodes: list[dict[str, object]] = [
        {
            "label": _part_label(p) or "Episode",
            "season": p.season_number,
            "episode": p.episode_number,
            "title": scrub_control(p.title) or None,
            "finished": p.finished,
            "position_s": p.position_s,
            "duration_s": p.duration_s,
        }
        for p in parts
    ]
    last = play.parts[-1] if play.parts else None
    runtime = play.runtime_s or (last.duration_s if last and len(parts) == 1 else None)
    progress: dict[str, object] | None = None
    if last and not play.finished and last.position_s and last.duration_s:
        stopped = f"{_duration(last.position_s)} of {_duration(last.duration_s)}"
        progress = {
            "position_s": last.position_s,
            "duration_s": last.duration_s,
            "fraction": min(1.0, round(last.position_s / last.duration_s, 4)),
            "text": stopped,
        }
    episode_range = _episode_range(parts)
    summary = episode_range or (f"{len(parts)} episodes" if len(parts) > 1 else "")
    if len(parts) == 1:
        summary = _part_label(parts[0])
    shown = f"{title} ({play.year})" if play.year else title
    running = (
        not play.finished
        and last is not None
        and (play.username, last.rating_key) in playing
        and _latest_sitting(play, now)
    )
    moment = "Finished" if play.finished else "Playing" if running else "Stopped"
    fields = [_field("who", "Who", play.username), _time_field(play.created_at, moment)]
    if play.started_at != play.created_at:
        fields.append(
            _time_field(play.started_at, "First episode ended", "first")
            if parts
            else _time_field(play.started_at, "First stopped", "first")
        )
    fields.append(_field("title", "Title", shown))
    if episode_range:
        fields.append(_field("episodes", "Episodes", episode_range))
    fields += [
        _field("episode", "Episode", f"{e['label']} ({'finished' if e['finished'] else 'started'})")
        for e in episodes
    ]
    if progress:
        fields.append(_field("progress", "Progress", str(progress["text"])))
    if runtime:
        fields.append(_field("runtime", "Runtime", _duration(runtime)))
    stopped_at = f"stopped at {progress['text']}" if progress and not running else ""
    return {
        "id": play.ref,
        "media_item_id": "",
        "action": "play",
        "action_label": label,
        "detail": "",
        "space_impact": "",
        "created_at": play.created_at,
        "title": title,
        "line_title": title,
        "plex_rating_key": play.title_key,
        "is_security": False,
        "summary": _DOT.join(p for p in (summary, stopped_at) if p),
        "actor": play.username,
        "ip": None,
        "fields": fields,
        "media_type": play.media_type,
        "finished": play.finished,
        "started_at": play.started_at,
        "episodes": episodes,
        "progress": progress,
        "runtime_text": _duration(runtime) if runtime else None,
        "year": play.year,
    }


def outcome_item(outcome: Outcome, *, in_full: bool) -> dict[str, object]:
    """What came of a request or a download in the shape of an event's item; the releases are
    told *in_full* alone."""
    title, part = outcome.title, outcome.part
    chosen = outcome.what.startswith("chosen")
    said = f"{outcome.before} {title} {outcome.after}".strip()
    fields = [
        _field("who", "Who", outcome.who or "mediaman, by itself"),
        _time_field(outcome.created_at),
        _field("event", "Event", said[:1].upper() + said[1:]),
        _field("title", "Title", title),
        _field("episodes", "Episodes", part),
        _field("why", "Why", outcome.why),
    ]
    if in_full:
        fields += [
            _field("release", _several("Release", outcome.releases), "\n".join(outcome.releases)),
            _field("quality", "Quality", ", ".join(outcome.qualities)),
        ]
    return {
        "id": outcome.ref,
        "media_item_id": "",
        "action": outcome.what,
        "action_label": outcome.after,
        "detail": "",
        "space_impact": "",
        "created_at": outcome.created_at,
        "title": title,
        "line_title": title,
        "plex_rating_key": None,
        "media_type": outcome.kind,
        "tmdb_id": outcome.tmdb_id,
        "is_security": False,
        "summary": _DOT.join(p for p in (part, outcome.why if chosen else "") if p),
        "actor": outcome.who or None,
        "ip": None,
        "fields": fields,
        "before": outcome.before,
        "after": outcome.after,
    }


def _several(word: str, of: Collection[str]) -> str:
    return word if len(of) < 2 else word + "s"


def shown_name(who: Who) -> str:
    """*who*'s name as a list says it: an address in a former user's stays in the details."""
    return hide_emails(who.name) if who.kind == "former" else who.name


def with_who(item: dict[str, object], who: Who) -> dict[str, object]:
    """*item* with whose it is; a person with no account now is said to have none."""
    fields = item["fields"]
    assert isinstance(fields, list)
    if who.kind == "former":
        fields = [
            f | {"value": f"{f['value']} (no longer has an account)"} if f["key"] == "who" else f
            for f in fields
        ]
    return item | {
        "fields": fields,
        "who": {"value": who.value, "name": shown_name(who), "kind": who.kind},
    }
