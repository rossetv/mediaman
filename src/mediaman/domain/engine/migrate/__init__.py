"""One-off move from Sonarr and Radarr into the engine's own library.

``mediaman-migrate-arr`` reads both apps with GET requests only (``arr_read``),
then runs the adopters in this order inside one transaction:

1. ``config.adopt_config(conn, data, report, now)``, which returns each app's arr
   profile id -> engine profile id
2. ``adopt_titles.adopt_titles(conn, data, report, now, tmdb=..., profiles=...)``
3. ``config.adopt_blocklist(conn, data, report, now)``, once the titles are there

A dry run then runs ``numbering_check.compare_numbering`` on its copy, to report where
the engine's own numbering would differ from Sonarr's.

``conn`` is the open database connection, ``now`` an ISO-8601 UTC string,
``report`` a ``report.MigrationReport`` and ``data`` a dict of raw arr JSON
(lists of dicts, as the apps return them), keyed:

- ``sonarr_series``, ``radarr_movies``
- ``sonarr_episodes``, ``sonarr_episodefiles``: ``{series_id: [...]}``
- ``radarr_moviefiles``
- ``sonarr_blocklist``, ``radarr_blocklist``
- ``sonarr_profiles``, ``radarr_profiles``
- ``sonarr_rootfolders``, ``radarr_rootfolders``

An app that was not given has empty values under all its keys. An adopter
neither commits nor rolls back: the command does, so a dry run writes nothing.
It records what it did on ``report`` with ``adopted``, ``skipped``,
``unresolved`` and ``numbering_difference``.
"""
