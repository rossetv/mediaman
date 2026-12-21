"""One-off move from Sonarr and Radarr into the engine's own library.

``service`` runs it, for the ``mediaman-migrate-arr`` command and for the setup page:
``service.dry_run`` on a copy of the database, ``service.apply`` on the real one. It reads
both apps with GET requests only (``arr_read``), then runs the adopters in this order, each
committed on its own:

1. ``config.adopt_config(conn, data, report, now)``, which returns each app's arr
   profile id -> engine profile id
2. ``adopt_titles.adopt_titles(conn, data, report, now, tmdb_ids=..., profiles=...,
   checkpoint=...)``, committed a few titles at a time; ``tmdb_ids`` comes from
   ``adopt_titles.find_tmdb_ids``, run before with no write open
3. ``config.adopt_blocklist(conn, data, report, now)``, once the titles are there

The command's dry run then runs ``numbering_check.compare_numbering`` on its copy, to report
where the engine's own numbering would differ from Sonarr's.

``conn`` is the open database connection, ``now`` an ISO-8601 UTC string,
``report`` a ``report.MigrationReport`` and ``data`` a dict of raw arr JSON
(lists of dicts, as the apps return them), keyed:

- ``sonarr_series``, ``radarr_movies``
- ``sonarr_episodes``, ``sonarr_episodefiles``: ``{series_id: [...]}``
- ``radarr_moviefiles``
- ``sonarr_blocklist``, ``radarr_blocklist``
- ``sonarr_profiles``, ``radarr_profiles``
- ``sonarr_rootfolders``, ``radarr_rootfolders``

``sonarr_episodes``, ``sonarr_episodefiles`` and ``radarr_moviefiles`` may instead be objects
whose ``get`` reads from the app when asked, which the service uses so that only one title's
episodes and files are in memory at a time (``arr_read.PerSeries``, ``MovieFilesByMovie``).
The title lists and blocklists hold only the fields the adopters read.

An app that was not given has empty values under all its keys. An adopter
neither commits nor rolls back: the service does, and a dry run runs it all on a
copy of the database.
It records what it did on ``report`` with ``adopted``, ``skipped``,
``unresolved`` and ``numbering_difference``.
"""
