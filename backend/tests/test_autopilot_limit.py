"""A full daily video limit makes a scheduled video wait; it never turns the product off."""
from datetime import datetime, timezone

from fastapi import HTTPException

from backend import autopilot, campaign_api
from backend.tests.test_autopilot import setup


def test_a_full_daily_limit_makes_the_video_wait(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    early = datetime(2026, 12, 27, 22, 0, tzinfo=timezone.utc)
    autopilot.save(autopilot.Plan(product="holiday", board="123", time="15:00", zone="America/Los_Angeles", enabled=True), now=early)

    def full():
        raise HTTPException(429, "Today's video capacity has been reached. Please return tomorrow.")
    real = campaign_api.studio.reserve_hosted_render
    monkeypatch.setattr(campaign_api.studio, "reserve_hosted_render", full)
    for minute in (1, 30):
        autopilot.tick(datetime(2026, 12, 27, 23, minute, tzinfo=timezone.utc))       # 3 PM Pacific
        plan = autopilot.plans()[0]
        assert plan["enabled"] and plan["note"] == autopilot.WAITING
    monkeypatch.setattr(campaign_api.studio, "reserve_hosted_render", real)
    autopilot.tick(datetime(2026, 12, 28, 0, 1, tzinfo=timezone.utc))                 # 4:01 PM: the limit has reset
    with campaign_api.database() as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    assert autopilot.plans()[0]["enabled"]
