from contextlib import closing
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import ad_results, daily_report


def test_report_lists_posts_with_change_and_needs_the_key(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setattr(ad_results, "refresh_report", lambda: None)
    with closing(ad_results.database()) as db, db:
        key = ad_results.add_subject(db, ad_results.Subject(platform="YouTube", scope="Post",
              label="Jar opener", reference="https://www.youtube.com/shorts/abcDEF12345"))
        ad_results.save(db, key, "YouTube API", "Lifetime snapshot", "", "2026-11-28", {"views": 150, "likes": 1})
        ad_results.save(db, key, "YouTube API", "Lifetime snapshot", "", "2026-11-29", {"views": 197, "likes": 1, "comments": 0})
    text = daily_report.build()
    assert "- Jar opener (YouTube): 197 views (+47 since the last report), 1 like, 0 comments" in text
    assert "AUTOPILOT" in text and "NEWSPAPER FREE-TRIAL LINKS" in text
    assert text.index("Jar opener") < text.index("A Season for Everyone")   # most viewed first

    app = FastAPI()
    app.include_router(daily_report.router)
    secret = "k" * 40
    with TestClient(app) as client:
        assert client.get("/api/v1/daily-report/" + secret).status_code == 404   # no key configured
        monkeypatch.setenv("TRAFFICLIFT_REPORT_KEY", secret)
        assert client.get("/api/v1/daily-report/wrong").status_code == 404
        good = client.get("/api/v1/daily-report/" + secret)
        assert good.status_code == 200 and "Jar opener" in good.text and good.headers["cache-control"] == "no-store"


def test_report_is_emailed_once_a_day_after_the_set_time(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setattr(ad_results, "refresh_report", lambda: None)
    monkeypatch.setattr(daily_report, "last_try", 0.0)
    sent = []
    monkeypatch.setattr(daily_report, "send", lambda settings, text, day: sent.append((settings, text, day)))
    after = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)    # 10:00 AM Pacific
    before = datetime(2026, 12, 2, 17, 0, tzinfo=timezone.utc)   # 9:00 AM Pacific

    for name in ("USER", "PASSWORD", "TO", "TIME", "ZONE", "HOST"):
        monkeypatch.delenv("TRAFFICLIFT_REPORT_EMAIL_" + name, raising=False)
    assert daily_report.email_tick(after) is False and not sent    # no email login: nothing is sent

    monkeypatch.setenv("TRAFFICLIFT_REPORT_EMAIL_USER", "owner@example.com")
    monkeypatch.setenv("TRAFFICLIFT_REPORT_EMAIL_PASSWORD", "abcd efgh ijkl mnop")
    assert daily_report.email_tick(before) is False and not sent   # too early
    assert daily_report.email_tick(after) is True
    settings, text, day = sent[0]
    assert settings["to"] == "owner@example.com" and settings["password"] == "abcdefghijklmnop"
    assert day == "2026-12-02" and text.startswith("TrafficLift daily report") and "AUTOPILOT" in text
    monkeypatch.setattr(daily_report, "last_try", 0.0)
    assert daily_report.email_tick(after) is False and len(sent) == 1   # only once a day


def test_a_failed_email_is_tried_again_later_not_at_once(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setattr(ad_results, "refresh_report", lambda: None)
    monkeypatch.setattr(daily_report, "last_try", 0.0)
    monkeypatch.setenv("TRAFFICLIFT_REPORT_EMAIL_USER", "owner@example.com")
    monkeypatch.setenv("TRAFFICLIFT_REPORT_EMAIL_PASSWORD", "x" * 16)
    tries = []

    def fail(settings, text, day):
        tries.append(day)
        raise OSError("mail server did not answer")
    monkeypatch.setattr(daily_report, "send", fail)
    now = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
    try:
        daily_report.email_tick(now)
    except OSError:
        pass
    assert daily_report.email_tick(now) is False and len(tries) == 1   # waits before the next try
    monkeypatch.setattr(daily_report, "last_try", 0.0)
    monkeypatch.setattr(daily_report, "send", lambda settings, text, day: tries.append("ok"))
    assert daily_report.email_tick(now) is True and tries[-1] == "ok"
