"""The made-up library every screen of evict-on-demand shows: one set of facts for all of them.

Today is Saturday 12 Dec 2026. Sizes are in the app's GB (2**30 bytes). In the usual state:

- /media/movies is 700 GB with 25 GB free; /media/tv is 938 GB with 20 GB free; each keeps 20 GB.
- Movies 35 (8 kept, 3 not reclaimable, 1 arrived today, 23 reclaimable: 488 of 604 GB),
  TV 15 (1 kept, 14 reclaimable: 598 of 716 GB), Anime 7 (1 kept, 6 reclaimable: 103 of 128 GB).
- So 1.19 TB is reclaimable in 43 titles, and 5 GB + 1.19 TB is available.

A line entry's ``touched`` is its last watch, or its arrival when never watched; each disk's
line is longest untouched first.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

GB = 1 << 30
# How many episodes a season has, unless its show says otherwise.
EPISODES = 8
TODAY = "2026-12-12"
# The instant the app believes it is when a state is applied; its clock runs on from there.
NOW = "2026-12-12T12:00:00+00:00"

MOVIES_DISK = "/media/movies"
TV_DISK = "/media/tv"
# (total GB, free GB) of each disk in the usual state.
DISKS = {MOVIES_DISK: (700, 25), TV_DISK: (938, 20)}
KEEP_FREE_GB = 20
DAILY_LIMIT_GB = 250

# Plex library id: (name, kind, folder).
LIBRARIES = {
    "1": ("Movies", "movie", MOVIES_DISK),
    "2": ("TV Shows", "tv", TV_DISK),
    "3": ("Anime", "anime", TV_DISK),
}


@dataclass(frozen=True)
class Movie:
    title: str
    gb: float
    added: str
    watched: str | None = None
    #: reclaimable, kept, none_found, hand_picked, not_tracked or arrived_today
    status: str = "reclaimable"
    year: int = 2019


@dataclass(frozen=True)
class Show:
    title: str
    #: season number: GB
    seasons: dict[int, float]
    added: str
    watched: str | None = None
    status: str = "reclaimable"
    anime: bool = False
    year: int = 2018
    #: seasons whose copy cannot be found, though the show may go
    stuck: dict[int, str] = field(default_factory=dict)
    #: season number: its episodes, where not ``EPISODES``
    counts: dict[int, int] = field(default_factory=dict)
    #: season number: how many of its episodes are here, where not all
    here: dict[int, int] = field(default_factory=dict)
    #: season number: its first air date, of a season TMDB lists and the library holds none of
    unheld: dict[int, str] = field(default_factory=dict)

    def episodes(self, n: int) -> int:
        return self.counts.get(n, EPISODES)

    def episodes_here(self, n: int) -> int:
        return self.here.get(n, self.episodes(n))

    def air_dates(self, n: int) -> list[date]:
        """The day each episode of season *n* airs: three days apart, from March unless told."""
        first = self.unheld.get(n)
        year = self.year + max(n, 1) - 1
        start = date.fromisoformat(first) if first else date(year, 3, 3)
        return [start + timedelta(days=3 * e) for e in range(self.episodes(n))]


MOVIES = [
    # Each disk's line, longest untouched first.
    Movie("Brass Sparrow", 24, "2021-06-01", "2023-11-20", year=2016),
    Movie("Fourteen Summers", 22, "2022-03-01", "2024-10-02", year=2017),
    Movie("Midnight at the Orchard", 26, "2024-12-10", year=2024),
    Movie("Salt and Ember", 18, "2023-02-01", "2025-06-14"),
    Movie("Paper Cranes Over Dover", 20, "2023-05-01", "2025-11-30"),
    Movie("The Salt Merchant", 21, "2024-01-01", "2026-01-05"),
    Movie("Bramble & Finch", 19, "2024-02-01", "2026-02-10"),
    Movie("A Quiet Collision", 23, "2024-03-01", "2026-03-03"),
    Movie("The Blue Hour", 25, "2024-04-01", "2026-03-28"),
    Movie("Quarter Past Midnight", 17, "2024-05-01", "2026-04-19"),
    Movie("Lowlands", 22, "2024-06-01", "2026-05-07"),
    Movie("The Last Ferry to Orsay", 20, "2024-07-01", "2026-05-30"),
    Movie("The Ferryman's Table", 24, "2024-08-01", "2026-06-21"),
    Movie("The Honest Forger", 18, "2024-09-01", "2026-07-12"),
    Movie("Echoes of Aldermoor", 21, "2024-10-01", "2026-08-02"),
    Movie(
        "The Extraordinarily Long Title of a Film That Keeps on Going and Going",
        19,
        "2024-11-01",
        "2026-08-25",
    ),
    Movie("A Long Way Down the Lane", 23, "2025-01-01", "2026-09-14"),
    Movie("The Clockmaker's Apprentice", 22, "2025-02-01", "2026-10-03"),
    Movie("Silver Fathom", 20, "2025-03-01", "2026-10-20"),
    Movie("Orchard Hours", 26, "2025-04-01", "2026-11-04"),
    Movie("Harrowgate Bells", 18, "2025-05-01", "2026-11-18"),
    # Evicted on 9 Dec, downloaded again on 10 Dec.
    Movie("Copper Lane", 25, "2026-12-10T08:30:00", year=2021),
    # Its room was made yesterday.
    Movie("Quiet Engines", 15, "2026-12-11T05:00:00", year=2026),
    Movie("Kestrel Point", 12, "2023-01-10", "2026-06-01", "kept"),
    Movie("Glasswater", 9, "2023-02-10", "2026-07-01", "kept"),
    Movie("Orbit Seven", 11, "2023-03-10", "2026-08-01", "kept"),
    Movie("Cinder Road", 8, "2023-04-10", "2026-09-01", "kept"),
    Movie("Hollow Tide", 10, "2023-05-10", "2026-10-01", "kept"),
    Movie("Afterglow Station", 9, "2023-06-10", "2026-11-01", "kept"),
    Movie("Neon Parish", 7, "2023-07-10", "2026-11-20", "kept"),
    Movie("Tin Kingdom", 8, "2023-08-10", "2026-12-01", "kept"),
    Movie("Northbound Echo", 10, "2022-01-10", "2024-01-01", "none_found"),
    Movie("Pale Meridian", 9, "2022-02-10", "2024-02-01", "hand_picked"),
    Movie("The Cartographer's Daughter", 11, "2022-03-10", "2024-03-01", "not_tracked"),
    Movie("The Weight of Rain", 12, "2026-12-12T07:00:00", status="arrived_today", year=2026),
]

SHOWS = [
    Show("Dockside", {1: 12, 2: 11}, "2022-05-01", "2024-09-15"),
    Show("Iron Petal Academy", {1: 9}, "2025-02-01", anime=True),
    # Season 2 was evicted on 9 Dec; Season 1 has no copy to download again, so it stays.
    Show("The Long Coast", {1: 20, 3: 19}, "2023-01-01", "2025-12-01", stuck={1: "hand_picked"}),
    Show("Signal Fires", {1: 30}, "2023-02-01", "2025-12-08"),
    Show("Lantern Street Blues", {1: 22, 2: 26}, "2024-01-01", "2026-01-12"),
    Show("Salt Marsh Detectives", {1: 26, 2: 26}, "2024-02-01", "2026-02-14"),
    Show("The Tuesday Club", {1: 41}, "2024-03-01", "2026-03-15"),
    Show("Orchard Street", {1: 27, 2: 28}, "2024-04-01", "2026-04-16"),
    Show("Coldwater Bay", {1: 44}, "2024-05-01", "2026-05-17"),
    Show("Night Shift Radio", {1: 39}, "2024-06-01", "2026-06-18"),
    Show("Parish Council", {1: 20, 2: 26}, "2024-07-01", "2026-07-19"),
    Show("Meridian Row", {1: 50}, "2024-08-01", "2026-08-20"),
    Show("Harrow Lane", {1: 28, 2: 29}, "2024-09-01", "2026-09-21"),
    Show("Fox & Fable", {1: 29, 2: 29}, "2024-10-01", "2026-10-22"),
    # Season 1's room was made on 9 Dec; Season 2 lands when room is made today.
    Show("Brightwater", {1: 36}, "2026-12-09T10:30:00", year=2025),
    Show("Little Hours", {1: 25, 2: 24, 3: 25, 4: 24}, "2021-01-01", "2026-11-28", "kept"),
    Show("Tides of Kaen", {1: 18}, "2025-03-01", "2026-02-01", anime=True),
    Show("Ghost Lantern Express", {1: 20}, "2025-04-01", "2026-04-01", anime=True),
    Show("Cloud Baker", {1: 16}, "2025-05-01", "2026-06-01", anime=True),
    Show("Starlight Courier", {1: 22}, "2025-06-01", "2026-08-01", anime=True),
    Show("Eight Crows", {1: 18}, "2025-07-01", "2026-10-01", anime=True),
    Show("Moonlit Ronin", {1: 25}, "2022-01-01", "2026-09-09", "kept", anime=True),
]
#: How many of MOVIES and SHOWS every state has; a state may add its own after them.
DEFAULT_MOVIES, DEFAULT_SHOWS = len(MOVIES), len(SHOWS)
#: Titles only TMDB knows, and the people its search finds: (name, department, known for).
#: Each is one state's alone.
OUTSIDE_MOVIES: list[Movie] = []
OUTSIDE_SHOWS: list[Show] = []
PEOPLE_FOUND: list[tuple[str, str, str]] = []
#: Titles that have no poster.
NO_POSTER: set[str] = set()


@dataclass(frozen=True)
class Eviction:
    title: str
    gb: float
    at: str
    #: ``for:<title>`` or ``keep_free:<disk>``, as the evictor writes it
    detail: str
    #: None for a movie, else the show and its season
    show: str | None = None
    season: int | None = None
    #: False for an eviction from before the evictor recorded the room it kept free
    keep_free_recorded: bool = True
    #: When someone last watched it
    watched: str = "2024-12-03T20:00:00"


EVICTIONS = [
    Eviction(
        "Windward",
        20.5,
        "2026-12-12T04:40:00",
        f"keep_free:{MOVIES_DISK}",
        watched="2024-11-20T20:00:00",
    ),
    Eviction("The Lantern Keepers", 14.2, "2026-12-11T03:10:30", "for:Quiet Engines"),
    Eviction(
        "Sundial", 8.6, "2026-12-11T03:10:00", "for:Quiet Engines", watched="2025-06-10T20:00:00"
    ),
    Eviction(
        "Season 2",
        29.3,
        "2026-12-09T09:49:20",
        "for:Brightwater · Season 1",
        "Cobblestone Kings",
        2,
        watched="2025-04-12T20:00:00",
    ),
    Eviction(
        "Season 2",
        9,
        "2026-12-09T09:49:00",
        "for:Brightwater · Season 1",
        "The Long Coast",
        2,
        watched="2025-10-10T20:00:00",
    ),
    Eviction("Copper Lane", 25, "2026-12-09T05:00:00", f"keep_free:{MOVIES_DISK}"),
    Eviction("Tallow Hill", 17.1, "2026-12-08T06:12:00", f"keep_free:{MOVIES_DISK}"),
    Eviction("Harbour Lights", 16.4, "2026-11-28T06:00:00", f"keep_free:{MOVIES_DISK}"),
    Eviction("A Field in June", 12.2, "2026-11-28T06:00:30", f"keep_free:{MOVIES_DISK}"),
    Eviction("Season 2", 21.0, "2026-11-27T07:15:00", f"keep_free:{TV_DISK}", "Northern Line", 2),
    Eviction("Season 1", 19.5, "2026-11-27T07:15:30", f"keep_free:{TV_DISK}", "Northern Line", 1),
    Eviction("Copper Sky", 13.8, "2026-11-21T05:30:00", "for:Glasswater"),
    Eviction("The Understudy", 11.1, "2026-11-21T05:30:30", "for:Glasswater"),
    Eviction("Season 1", 18.0, "2026-11-20T08:00:00", f"keep_free:{TV_DISK}", "Low Tide Radio", 1),
    Eviction("Marrow", 15.3, "2026-11-16T06:45:00", f"keep_free:{MOVIES_DISK}"),
    Eviction(
        "Glass Orchard",
        10.7,
        "2026-11-15T14:00:00",
        f"keep_free:{MOVIES_DISK}",
        keep_free_recorded=False,
    ),
    # Low Tide Radio went season by season: all three are evicted, the show is not in the library.
    Eviction("Season 2", 17.5, "2026-11-20T08:00:30", f"keep_free:{TV_DISK}", "Low Tide Radio", 2),
    Eviction("Season 3", 16.0, "2026-11-20T08:01:00", f"keep_free:{TV_DISK}", "Low Tide Radio", 3),
]
# Deleted by hand by an admin: not evictions, so only History's Deletions shows them.
DELETIONS = [
    ("Wildflower Protocol", 14.6, "2026-12-05T18:20:00"),
    ("Seventh Mile", 11.9, "2026-12-02T21:05:00"),
]
# Downloaded again after its eviction, and back on disk.
CAME_BACK = {"Copper Lane": "2026-12-10T08:00:00"}
# The line in History about the scheduled deletions called off when evict-on-demand came in.
UPGRADE_AT = "2026-11-15T08:00:00"
UPGRADE_CALLED_OFF = 15
# "3 weeks ago, by you (41 minutes in)"
LANTERN_KEEPERS_PLACE = ("2026-11-21T20:00:00", 41 * 60, 112 * 60)
# Where amy left The Long Coast's Season 2: (when, episode, seconds in, episode length).
LONG_COAST_PLACE = ("2026-11-02T20:00:00", 3, 32 * 60, 45 * 60)

# Today's run that makes room on /media/tv for Brightwater · Season 2, one eviction a step.
MAKING_ROOM_FOR = ("Brightwater", 2, 41)
MAKING_ROOM = [("Dockside", 2), ("Dockside", 1), ("Iron Petal Academy", 1), ("The Long Coast", 3)]
MAKING_ROOM_AT = "2026-12-12T12:13:00"
# What waits for room on /media/movies, and what the daily limit holds on /media/tv.
WAITING = ("Paper Lanterns", 38)
LIMIT = ("The Hollow Archive", 262)
