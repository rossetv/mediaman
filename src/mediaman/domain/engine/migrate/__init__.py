"""One-off move from Sonarr and Radarr into the engine's own library.

``mediaman-migrate-arr`` reads both apps with GET requests only (``arr_read``),
then runs the adopters in this order inside one transaction:

1. ``config.adopt_config(conn, data, report, now)``
2. ``adopt_titles.adopt_titles(conn, data, report, now)``

``conn`` is the open database connection, ``now`` an ISO-8601 UTC string,
``report`` a ``report.MigrationReport`` and ``data`` a dict of raw arr JSON
(lists of dicts, as the apps return them), keyed:

- ``sonarr_series``, ``radarr_movies``
- ``sonarr_episodes``, ``sonarr_episodefiles``: ``{series_id: [...]}``
- ``radarr_moviefiles``
- ``sonarr_blocklist``, ``radarr_blocklist``, ``sonarr_history``, ``radarr_history``
- ``sonarr_profiles``, ``radarr_profiles``
- ``sonarr_rootfolders``, ``radarr_rootfolders``
- ``sonarr_naming``, ``radarr_naming``: the one naming-config dict, or ``{}``
- ``sonarr_tags``, ``radarr_tags``

An app that was not given has empty values under all its keys. An adopter
neither commits nor rolls back: the command does, so a dry run writes nothing.
It records what it did on ``report`` with ``adopted``, ``skipped``,
``unresolved`` and ``numbering_difference``.
"""
