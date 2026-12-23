"""A point of Activity as the page reads it: the line, CPU and memory, each cut by who used it,
with one line on what keeps it busy. A part that cannot be told apart is None and counted in
the rest; a measure nobody can tell has no total.
"""

from __future__ import annotations

from collections.abc import Mapping

Point = dict[str, object]
Parts = dict[str, float | None]

# Below these a measure is said to be idle rather than blamed on whoever uses most of it.
_QUIET_LINE = 1_000_000  # bytes a second
_QUIET_CPU = 15
_FULL_MEM, _FILLING_MEM = 90, 78

_WORDS = {
    "dl": "Mostly downloads",
    "watch": "Mostly people watching",
    "plex": "Mostly Plex",
    "mm": "mediaman itself",
    "other": "Mostly other things",
}


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def _share(used: float | None, total: float | None) -> float | None:
    return None if used is None or not total else round(used / total * 100, 2)


def _of_whole(total: float | None, parts: Parts) -> Parts:
    known = sum(v for v in parts.values() if v is not None)
    other = None if total is None else round(max(0.0, total - known), 2)
    return {"total": total, **parts, "other": other}


def measured(point: Mapping[str, object], mem_total: float | None) -> dict[str, Parts]:
    """*point* as its three measures: the line in bytes a second, CPU and memory in percent of
    the server, of which *mem_total* bytes are the whole."""
    apps = point.get("apps")
    apps = apps if isinstance(apps, dict) else {}

    def app(name: str, figure: int) -> float | None:
        pair = apps.get(name)
        return _number(pair[figure]) if pair else None

    line = {
        "dl": _number(point.get("dl")),
        "plex": _number(point.get("watch")),
        "mm": _number(point.get("mm")),
    }
    known = [v for v in line.values() if v is not None]
    plex_mem = _number(point.get("plex_mem_pct"))
    return {
        "net": {"total": sum(known) if known else None, **line},
        "cpu": _of_whole(
            _number(point.get("cpu")),
            {"dl": app("nzbget", 0), "plex": app("plex", 0), "mm": app("mediaman", 0)},
        ),
        "mem": _of_whole(
            _number(point.get("mem_pct")),
            {
                "dl": _share(app("nzbget", 1), mem_total),
                "plex": _share(app("plex", 1), mem_total) if plex_mem is None else plex_mem,
                "mm": _share(app("mediaman", 1), mem_total),
            },
        ),
    }


def _most(parts: Parts, *, line: bool = False) -> str:
    known = {k: v for k, v in parts.items() if k != "total" and v is not None}
    top = max(known, key=lambda k: known[k])
    return _WORDS["watch" if line and top == "plex" else top]


def said(
    measures: Mapping[str, Parts],
    *,
    sources: Mapping[str, str] | None = None,
    converting: int = 0,
) -> dict[str, str]:
    """One true line about each of *measures*. With *sources* it is of now, and *converting*
    videos are being converted; without, it is of a past moment, of which only who used most
    is known."""
    plex = None if sources is None else sources.get("plex")
    nzbget = None if sources is None else sources.get("nzbget")
    unseen = "Nothing recorded"
    if sources is not None:
        unseen = {"down": "Plex isn’t answering", "off": "Plex isn’t set up"}.get(
            plex or "", "Not known yet"
        )

    net = measures["net"]
    if net["total"] is None:
        line = "Nothing recorded" if sources is None else "Not known yet"
    elif nzbget == "down":
        line = "Without downloads"
    elif plex == "down":
        line = "Without what Plex sends"
    elif net["total"] < _QUIET_LINE:
        line = "Hardly used"
    else:
        line = _most(net, line=True)

    cpu = measures["cpu"]
    if cpu["total"] is None:
        busy = unseen
    elif cpu["total"] < _QUIET_CPU:
        busy = "Not busy"
    else:
        busy = _most(cpu)
        if converting and busy == _WORDS["plex"]:
            videos = "a video" if converting == 1 else f"{converting} videos"
            busy = f"Plex, converting {videos}"

    mem = measures["mem"]["total"]
    if mem is None:
        full = unseen
    else:
        full = (
            "Nearly full"
            if mem > _FULL_MEM
            else "Getting full"
            if mem > _FILLING_MEM
            else ("Plenty free")
        )
    return {"net": line, "cpu": busy, "mem": full}


def _shows(measure: str, total: float | None) -> int:
    """What a measure's figure shows: nothing known, or which side of its words' thresholds."""
    if total is None:
        return -1
    if measure == "mem":
        return (total > _FILLING_MEM) + (total > _FULL_MEM)
    return int(total >= (_QUIET_LINE if measure == "net" else _QUIET_CPU))


def steady(now: Mapping[str, Parts], recent: Mapping[str, Parts]) -> dict[str, Parts]:
    """What the line under each figure is said from: *recent*, the mean of the last readings, so
    it does not flip with each, but *now*'s own where its figure shows another thing."""
    return {
        name: recent[name]
        if _shows(name, parts["total"]) == _shows(name, recent[name]["total"])
        else parts
        for name, parts in now.items()
    }


def told(point: Mapping[str, object], mem_total: float | None) -> Point:
    """A reading, taken now or kept in the history, as the page takes it."""
    measures = measured(point, mem_total)
    out: Point = {"at": point["at"], **measures, "why": said(measures)}
    if point.get("partial"):
        out["partial"] = True
    return out
