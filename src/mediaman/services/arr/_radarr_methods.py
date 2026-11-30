"""Radarr-specific methods for ``ArrClient``.

Mixed into the unified client.  Every method here calls
``self._require_movie(...)`` first so a Sonarr-flavoured client gets
``ArrKindMismatch`` instead of a confusing 404 from the Radarr URL
shape.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any, cast

from mediaman.services.arr import _library_hold
from mediaman.services.arr._transport import ArrUpstreamError
from mediaman.services.arr._types import RadarrMovie

logger = logging.getLogger(__name__)


class _RadarrMixin:
    """Radarr (``kind="movie"``) operations.

    Every method asserts the client kind via
    ``_require_movie`` so a
    Sonarr-flavoured client raises ``ArrKindMismatch`` rather than
    silently issuing the wrong URL shape.
    """

    def get_movies(self) -> list[RadarrMovie]:
        self._require_movie("get_movies")  # type: ignore[attr-defined]
        return cast(list[RadarrMovie], self._get_list("/api/v3/movie"))  # type: ignore[attr-defined]

    def get_movie_by_id(self, movie_id: int) -> RadarrMovie:
        """Return a single movie by its Radarr ID.

        Raises ``ArrUpstreamError`` when Radarr returns a non-dict response.
        """
        self._require_movie("get_movie_by_id")  # type: ignore[attr-defined]
        data = self._get(f"/api/v3/movie/{movie_id}")  # type: ignore[attr-defined]
        if not isinstance(data, dict):
            raise ArrUpstreamError(
                f"Radarr returned unexpected type for movie {movie_id}: {type(data).__name__}"
            )
        return cast(RadarrMovie, data)

    def delete_movie(self, movie_id: int) -> None:
        """Delete a movie from Radarr and its files from disk."""
        self._require_movie("delete_movie")  # type: ignore[attr-defined]
        # ``self.spec.exclusion_param`` carries the per-flavour spelling
        # — see ``delete_series`` for the rationale.
        self._delete(  # type: ignore[attr-defined]
            f"/api/v3/movie/{movie_id}?deleteFiles=true&{self.spec.exclusion_param}=true"  # type: ignore[attr-defined]
        )

    def delete_movie_file(self, movie_file_id: int) -> None:
        """Delete one file of a movie from disk via Radarr; the movie stays, monitored as it was."""
        self._require_movie("delete_movie_file")  # type: ignore[attr-defined]
        try:
            self._delete(f"/api/v3/moviefile/{int(movie_file_id)}")  # type: ignore[attr-defined]
        finally:
            # Whatever came of it: one that failed may have been carried out.
            _library_hold.forget(self._url)  # type: ignore[attr-defined]

    def unmonitor_movie(self, movie_id: int, *, max_retries: int = 3) -> None:
        """Set ``monitored=False`` for *movie_id* in Radarr.

        Radarr v3 has no PATCH endpoint, so this is a read-modify-write
        on the full movie payload.  The retry loop tolerates concurrent
        writers — see ``_unmonitor_with_retry`` for the details.
        """
        self._require_movie("unmonitor_movie")  # type: ignore[attr-defined]

        def apply_unmonitor(movie: RadarrMovie) -> None:
            movie["monitored"] = False

        self._unmonitor_with_retry(  # type: ignore[attr-defined]
            fetch_entity=lambda: self.get_movie_by_id(movie_id),
            put_url=f"/api/v3/movie/{movie_id}",
            is_already_unmonitored=lambda movie: not bool(movie.get("monitored", False)),
            apply_unmonitor=apply_unmonitor,
            log_prefix="radarr.unmonitor_movie",
            log_id=f"movie_id={movie_id}",
            max_retries=max_retries,
        )

    def remonitor_movie(self, movie_id: int, *, max_retries: int = 3) -> None:
        """Set ``monitored=True`` for *movie_id* and trigger a search.

        Raises ``SearchUnanswered`` when the search may be running all the same. Uses the same retry helper as ``unmonitor_movie`` so a transient
        PUT failure doesn't silently strand the movie in an unmonitored state.
        """
        self._require_movie("remonitor_movie")  # type: ignore[attr-defined]

        def apply_remonitor(movie: RadarrMovie) -> None:
            movie["monitored"] = True

        self._unmonitor_with_retry(  # type: ignore[attr-defined]
            fetch_entity=lambda: self.get_movie_by_id(movie_id),
            put_url=f"/api/v3/movie/{movie_id}",
            # For remonitor, "already done" means monitored is already True —
            # skip the PUT in that case but still trigger the search below.
            is_already_unmonitored=lambda movie: bool(movie.get("monitored", False)),
            apply_unmonitor=apply_remonitor,
            log_prefix="radarr.remonitor_movie",
            log_id=f"movie_id={movie_id}",
            max_retries=max_retries,
        )
        self._start_search({"name": "MoviesSearch", "movieIds": [movie_id]})  # type: ignore[attr-defined]

    def search_movie(self, movie_id: int) -> None:
        self._require_movie("search_movie")  # type: ignore[attr-defined]
        self._post(  # type: ignore[attr-defined]
            "/api/v3/command", {"name": "MoviesSearch", "movieIds": [movie_id]}
        )

    def rescan_movie(self, movie_id: int) -> None:
        """Ask Radarr to look at the movie's files on disk again; it does so in the background."""
        self._require_movie("rescan_movie")  # type: ignore[attr-defined]
        self._post(  # type: ignore[attr-defined]
            "/api/v3/command", {"name": "RescanMovie", "movieId": movie_id}
        )

    def add_movie(
        self, tmdb_id: int, title: str, quality_profile_id: int | None = None
    ) -> RadarrMovie:
        """Add a movie by TMDB ID and trigger a search.

        ``quality_profile_id`` is selected via
        ``_choose_quality_profile`` when not specified.  Raises
        ``ValueError`` if ``tmdb_id <= 0`` rather than letting Radarr
        return an opaque 400.
        """
        self._require_movie("add_movie")  # type: ignore[attr-defined]
        if tmdb_id <= 0:
            raise ValueError(f"tmdb_id must be positive, got {tmdb_id!r}")
        root_path = self._choose_root_folder()  # type: ignore[attr-defined]
        profile_id = (
            quality_profile_id if quality_profile_id is not None else self._choose_quality_profile()  # type: ignore[attr-defined]
        )
        movie_data = {
            "tmdbId": tmdb_id,
            "title": title,
            "qualityProfileId": profile_id,
            "rootFolderPath": root_path,
            "monitored": True,
            "addOptions": {"searchForMovie": True},
        }
        return cast(RadarrMovie, self._post("/api/v3/movie", movie_data))  # type: ignore[attr-defined]

    def get_movie_by_tmdb(self, tmdb_id: int) -> RadarrMovie | None:
        """Find a movie in the library by its TMDB ID, or ``None`` if not found.

        Uses Radarr's ``GET /api/v3/movie?tmdbId=`` server-side filter so a
        single lookup is one indexed query, not a full-library dump and
        linear scan. The endpoint returns a (possibly empty) list of the
        matching library entries.
        """
        self._require_movie("get_movie_by_tmdb")  # type: ignore[attr-defined]
        data = self._get_list(f"/api/v3/movie?tmdbId={tmdb_id}")  # type: ignore[attr-defined]
        if not data:
            logger.debug("get_movie_by_tmdb: no match for tmdb_id=%s", tmdb_id)
            return None
        return cast(RadarrMovie, data[0])

    def add_movie_tag(self, movie_id: int, tag_id: int) -> None:
        """Add a tag to a movie, leaving all else on it as it is; one it has is no change."""
        self._require_movie("add_movie_tag")  # type: ignore[attr-defined]

        def apply(movie: Mapping[str, Any]) -> None:
            tagged = cast(dict[str, Any], movie)
            tagged["tags"] = [*tagged.get("tags", []), tag_id]

        self._unmonitor_with_retry(  # type: ignore[attr-defined]
            fetch_entity=lambda: self.get_movie_by_id(movie_id),
            put_url=f"/api/v3/movie/{movie_id}",
            is_already_unmonitored=lambda movie: tag_id in (movie.get("tags") or []),
            apply_unmonitor=apply,
            log_prefix="radarr.add_movie_tag",
            log_id=f"movie_id={movie_id}",
        )

    def refuse_terms_for_movie_tag(self, tag_id: int, terms: Sequence[str]) -> None:
        """Make Radarr refuse releases named with any of *terms* for what carries the tag, in a
        release restriction of its own for the tag; run again it adds only the terms missing."""
        self._require_movie("refuse_terms_for_movie_tag")  # type: ignore[attr-defined]
        for restriction in self._get_list("/api/v3/restriction"):  # type: ignore[attr-defined]
            if restriction.get("tags") != [tag_id]:
                continue
            raw = restriction.get("ignored") or ""
            # Radarr keeps the terms as one comma-separated string; newer builds may use a list.
            have = [t.strip() for t in raw.split(",")] if isinstance(raw, str) else list(raw)
            have = [t for t in have if t]
            missing = [t for t in terms if t.lower() not in {h.lower() for h in have}]
            if missing:
                merged = [*have, *missing]
                restriction["ignored"] = ",".join(merged) if isinstance(raw, str) else merged
                self._put(f"/api/v3/restriction/{restriction['id']}", restriction)  # type: ignore[attr-defined]
            return
        self._post(  # type: ignore[attr-defined]
            "/api/v3/restriction",
            {"required": "", "ignored": ",".join(terms), "tags": [tag_id]},
        )
