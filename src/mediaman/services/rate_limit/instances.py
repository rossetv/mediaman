"""Shared rate-limiter instances used across multiple route modules.

Centralising these here prevents the same limiter being declared twice
(once in subscribers.py, once in settings.py) with potentially different
parameters that silently diverge over time.

Lives here rather than in ``infra`` so that ``infra`` does not import from
its sibling ``services.rate_limit``.
"""

from __future__ import annotations

from mediaman.services.rate_limit.limiters import RateLimiter

# Module-level globals required: per-request instantiation would discard
# the sliding-window state between requests, making the limits ineffective.
# Single-worker invariant: each limiter owns an internal threading.Lock
# (``RateLimiter._lock``), which serves as the
# required lock for this mutable module-level state. No additional
# module-scope lock is needed because every mutation path goes through that
# instance lock, not through module-level state changes.

# Newsletter send limiter — shared by subscribers.py (/api/newsletter/send).
# 3 sends per 5 minutes per admin, 10 per day.
NEWSLETTER_LIMITER = RateLimiter(max_attempts=3, window_seconds=300, max_per_day=10, key="actor")

# Settings write limiter — shared by settings.py and settings/crud.py.
# A single shared instance keeps the parameters in one place.
SETTINGS_WRITE_LIMITER = RateLimiter(
    max_attempts=20, window_seconds=60, max_per_day=200, key="actor"
)

# Saves that need a recent password check and lack it. They take nothing from the
# budget above, so that the page's own ask-then-retry costs one save. No daily cap: it
# would keep out for a day a person who has yet to be asked for the password.
SETTINGS_UNTICKETED_LIMITER = RateLimiter(max_attempts=30, window_seconds=60, key="actor")

# Service-test limiter for /api/settings/test/{service} — bounded so a
# logged-in admin (or an attacker who lifted a session cookie) cannot
# chain tests to flood Plex or the mail provider. 10 per minute, 60 per day per
# actor — generous for an operator clicking through every Test button
# during configuration but tight enough to kill abuse.
SETTINGS_TEST_LIMITER = RateLimiter(max_attempts=10, window_seconds=60, max_per_day=60, key="actor")

# The settings page's own checks, which run by themselves on every load, so that
# reloading the page leaves the Test buttons their budget. 40 per minute are five
# loads with all eight services, 400 a day fifty.
SETTINGS_AUTO_TEST_LIMITER = RateLimiter(
    max_attempts=40, window_seconds=60, max_per_day=400, key="actor"
)

# Subscriber add/remove limiter for the admin /api/subscribers endpoints.
# Looser than the newsletter-send limiter (which spawns mail) but still
# bounded so a compromised admin token cannot script thousands of
# add/remove operations. 5 per minute, 50 per day per actor.
SUBSCRIBER_WRITE_LIMITER = RateLimiter(
    max_attempts=5, window_seconds=60, max_per_day=50, key="actor"
)

# Manual-scan trigger limiter for /api/scan/trigger and the related
# admin-initiated scan operations. Manual scans are heavy (Plex
# round-trips + Sonarr/Radarr fan-out), so a much tighter cap than the
# settings limiter: 3 per minute, 20 per day per actor.
SCAN_TRIGGER_LIMITER = RateLimiter(max_attempts=3, window_seconds=60, max_per_day=20, key="actor")

# IP-bucketed limiters for the unauthenticated poster path, per /24 (IPv4) or /64
# (IPv6). A request without a valid signature gets 60 a minute, so the path cannot be
# scraped. A validly signed one was issued by mediaman for one rating key, and one
# newsletter holds a few dozen of them that every open of the mail fetches again, so it
# gets 600 a minute: still a cap on a leaked URL used to amplify bandwidth.
POSTER_PUBLIC_LIMITER = RateLimiter(max_attempts=60, window_seconds=60)
POSTER_SIGNED_LIMITER = RateLimiter(max_attempts=600, window_seconds=60)

__all__ = [
    "NEWSLETTER_LIMITER",
    "POSTER_PUBLIC_LIMITER",
    "POSTER_SIGNED_LIMITER",
    "SCAN_TRIGGER_LIMITER",
    "SETTINGS_AUTO_TEST_LIMITER",
    "SETTINGS_TEST_LIMITER",
    "SETTINGS_UNTICKETED_LIMITER",
    "SETTINGS_WRITE_LIMITER",
    "SUBSCRIBER_WRITE_LIMITER",
]
