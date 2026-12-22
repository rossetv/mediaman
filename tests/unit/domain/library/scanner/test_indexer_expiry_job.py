"""The indexers' expiry check is one of the scheduler's daily jobs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from mediaman.domain.library.scanner import scheduler
from mediaman.domain.mail import indexer_expiry


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_it_runs_each_morning_of_the_scans_time_zone_and_soon_after_a_start(mock_cls, monkeypatch):
    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance
    job_conn = MagicMock()
    runs = []
    monkeypatch.setattr(scheduler, "_open_db_for_job", lambda: job_conn)
    monkeypatch.setattr(
        indexer_expiry, "mail_expiring_indexers", lambda c, key: runs.append((c, key))
    )
    scheduler._scheduler = None
    try:
        scheduler.start_scheduler(scan_fn=lambda: None, secret_key="k", timezone="Europe/London")
    finally:
        scheduler._scheduler = None

    (job,) = [
        c
        for c in mock_instance.add_job.call_args_list
        if c.kwargs.get("id") == "indexer_expiry_mail"
    ]
    trigger = job.args[1]
    assert str(trigger.timezone) == "Europe/London"
    fields = {f.name: str(f) for f in trigger.fields}
    assert (fields["day"], fields["hour"], fields["minute"]) == ("*", "9", "0")
    assert job.kwargs["next_run_time"] - datetime.now(UTC) < timedelta(minutes=10)
    job.args[0]()
    assert runs == [(job_conn, "k")]
