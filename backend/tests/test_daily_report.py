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
    posts = text[text.index("POSTS"):]
    assert posts.index("Jar opener") < posts.index("A Season for Everyone")   # most viewed first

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


def test_report_shows_pinterest_and_tiktok_account_numbers(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setattr(ad_results, "refresh_report", lambda: None)
    assert "- Pinterest: no numbers saved yet" in daily_report.build()
    with closing(ad_results.database()) as db, db:
        tiktok = db.execute("SELECT id FROM subjects WHERE platform='TikTok' AND scope='Account'").fetchone()["id"]
        ad_results.save(db, tiktok, "TikTok Studio", "Reported period", "2026-11-30", "2026-12-06", {"views": 65, "followers": 55})
        ad_results.save(db, tiktok, "TikTok Studio", "Reported period", "2026-12-01", "2026-12-07", {"views": 3, "profile_views": 2, "followers": 56})
    text = daily_report.build()
    assert "PINTEREST AND TIKTOK (whole account)" in text
    assert "- TikTok (2026-12-01 to 2026-12-07): 3 video views (-62), 2 profile views, 56 followers (+1)" in text
    row = ad_results.Measurement(source="Pinterest Analytics", start="2026-12-01", end="2026-12-07", impressions=10, saves=1, followers=4)
    assert row.saves == 1 and row.followers == 4


def test_report_is_written_to_the_log_once_a_day(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setattr(ad_results, "refresh_report", lambda: None)
    before = datetime(2026, 12, 9, 17, 0, tzinfo=timezone.utc)     # 9:00 AM Pacific
    after = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)      # 10:00 AM Pacific
    with caplog.at_level("INFO", logger="backend.daily_report"):
        assert daily_report.log_tick(before) is False
        assert daily_report.log_tick(after) is True
        assert daily_report.log_tick(after) is False                # once a day
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("DAILYREPORT 2026-12-09 ")]
    assert lines[0].endswith("| TrafficLift daily report") and "001/" in lines[0]
    assert any(line.endswith("| AUTOPILOT") for line in lines)
    assert len(lines) == int(lines[0].split("/")[1].split("|")[0])


def test_email_stops_trying_after_four_failures_in_a_day(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_REPORT_EMAIL_USER", "owner@example.com")
    monkeypatch.setenv("TRAFFICLIFT_REPORT_EMAIL_PASSWORD", "app password here")
    monkeypatch.setattr(ad_results, "refresh_report", lambda: None)
    monkeypatch.setattr(daily_report, "tries", {})
    calls = []

    def fail(*args):
        calls.append(1)
        raise OSError("no connection")
    monkeypatch.setattr(daily_report, "send", fail)
    now = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)
    for _ in range(7):
        monkeypatch.setattr(daily_report, "last_try", 0.0)
        try:
            daily_report.email_tick(now)
        except OSError:
            pass
    assert len(calls) == 4


def test_report_names_recent_failed_reels_and_drops_old_ones(tmp_path, monkeypatch):
    from backend import facebook_publisher, instagram_publisher
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.delenv("TRAFFICLIFT_REPORT_EMAIL_ZONE", raising=False)
    now = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc).timestamp()
    day = 86400
    rows = [("a", now - 7 * day, "failed", "Old Comic"), ("b", now - 1 * day, "failed", "New Comic"),
            ("c", now - 4 * day, "check feed", "Old Slippers"), ("d", now - 2 * day, "check feed", "New Slippers"),
            ("e", now - 9 * day, "published and tracked", "Fine One"), ("f", now - 1 * day, "published and tracked", "Fine Two")]
    with closing(facebook_publisher.database()) as db, db:
        db.executemany("INSERT INTO reels(source,identifier,due,state,title,description,video_path) "
                       "VALUES('campaign',?,?,?,?,'','')", rows)
    assert daily_report.facebook_lines(now) == [
        "- check feed: 1\n  New Slippers, 2026-12-13", "- failed: 1\n  New Comic, 2026-12-14",
        "- published and tracked: 2"]
    text = daily_report.build(refresh=False)
    assert "Old Comic" not in text and "Old Slippers" not in text

    with closing(instagram_publisher.database()) as db, db:
        db.execute("INSERT INTO reels(source,identifier,due,state,title,description,video_path) "
                   "VALUES('campaign','g',?,'check profile','Maya','','')", (now - day,))
        db.execute("INSERT INTO reels(source,identifier,due,state,title,description,video_path) "
                   "VALUES('campaign','h',?,'failed','Old Maya','','')", (now - 5 * day,))
    assert daily_report.instagram_lines(now) == ["- check profile: 1\n  Maya, 2026-12-14"]
