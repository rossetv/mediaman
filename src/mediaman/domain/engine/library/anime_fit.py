"""Whether a show's files are still its episodes once its names are read as an anime's.

An anime's releases may be numbered through the whole show, so a name such as "Show - 17" is then
the seventeenth episode, whatever season its file lies under. A show whose own files say otherwise
is numbered differently from its releases, and read so would be given the wrong episodes.
"""

from __future__ import annotations

import posixpath
import re
import sqlite3
from collections import Counter
from collections.abc import Sequence

from mediaman.domain.engine.decide.reading import read_series
from mediaman.domain.engine.decide.types import Episode
from mediaman.domain.engine.library import store
from mediaman.domain.engine.library.namesakes import load_show, numbers_of
from mediaman.domain.engine.release.parse_tv import parse_series

#: "S02E05 - 017 - Title" and "S02E05 (017)": what follows the season's own number.
_BESIDE = re.compile(r"[-_. ]*[-(][-_. ]*(\d{2,3})(?=[_. ]*[-)])")


def misfit(conn: sqlite3.Connection, series_id: int) -> str | None:
    """Why the files of the show cannot all be shown to be the episodes they are held as, with the
    numbers it has now; None where they can, as for a show with no file."""
    show = load_show(conn, series_id)
    if show is None:
        return "it is gone"
    rows = store.list_episodes(conn, series_id)
    episodes = numbers_of(rows)
    given = Counter(e.absolute for e in episodes if e.season and e.absolute is not None)
    if twice := [n for n, count in given.items() if count > 1]:
        return f"absolute number {twice[0]} is held by more than one episode"
    series = store.get_series(conn, series_id)
    fixed = series is not None and series["numbering_source"] == "frozen"
    # Fixed numbers never change, and each new episode is counted on from them.
    if fixed and any(e.season and e.absolute is None for e in episodes):
        return "an episode of its fixed numbering has no absolute number"
    held: dict[int, list[Episode]] = {}
    for row, episode in zip(rows, episodes, strict=True):
        if row["file_id"] is not None:
            held.setdefault(row["file_id"], []).append(episode)
    for file in conn.execute(
        "SELECT id, relative_path, release_title FROM engine_episode_files WHERE series_id = ?",
        (series_id,),
    ):
        own = held.get(file["id"], [])
        if any(e.season and e.absolute is None for e in own):
            return "an episode with a file has no absolute number"
        name = posixpath.basename(file["relative_path"])
        release = file["release_title"]
        if own and not (
            _says(name, own, episodes, show.title, show.names)
            # A season's pack holds more than the file.
            and (not release or _says(release, own, episodes, show.title, show.names, pack=True))
        ):
            return f"{name} may be another episode"
    return None


def _says(
    name: str,
    own: Sequence[Episode],
    episodes: tuple[Episode, ...],
    title: str,
    aliases: tuple[str, ...],
    *,
    pack: bool = False,
) -> bool:
    """Whether *name*, read as an anime's, gives the episodes *own*; that of a special, which no
    absolute number counts, may say nothing."""
    read = read_series(
        parse_series(name, "anime"), names=(title,), aliases=aliases, episodes=episodes, anime=True
    )
    mine, said = {e.id for e in own}, set(read.episode_ids)
    if not said:
        return not any(e.season for e in own)
    # A number of the whole show given beside the season's own, where those alone were read.
    counted = set(read.series.absolute_episodes) - set(read.series.episodes)
    if beside := _BESIDE.match(read.series.after):
        counted.add(int(beside[1]))
    if not counted <= {n for e in own for n in (e.absolute, e.scene_absolute)}:
        return False
    return mine <= said if pack else mine == said
