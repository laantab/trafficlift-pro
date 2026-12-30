"""The Today screen reads every helper's own record, says plainly what failed, and never changes anything."""
from contextlib import closing
import datetime
import json

import pytest
from fastapi.testclient import TestClient

import trafficlift_pro as server
from backend import (auto_blog, auto_guide, autopilot, buffer_publisher, campaign_api, comment_replies, drive_backup,
                     facebook_publisher, growth_api, growth_youtube, pinterest_agent, scoreboard, today)

NOW = datetime.datetime(2026, 12, 30, 14, 0, tzinfo=today.ZONE)      # a Wednesday, 2 PM Pacific
AT = NOW.timestamp() - 3600
YESTERDAY = AT - 86400


@pytest.fixture
def owner(monkeypatch, tmp_path):
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    monkeypatch.delenv("TRAFFICLIFT_HOSTED_VIDEO", raising=False)
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    for module in (growth_api.studio, today.studio, campaign_api.studio, drive_backup):
        monkeypatch.setattr(module, "storage", lambda: tmp_path)
    monkeypatch.setattr(scoreboard, "refresh", lambda force=False: None)
    return TestClient(server.app)


def look():
    return {helper["name"]: helper for helper in today.summary(NOW)["helpers"]}


def plan(product, minute, job=None, status=None, name=None, **values):
    row = {"enabled": 1, "last_day": "", "note": "", "weekday": -1, **values}
    with closing(campaign_api.database()) as db, db:
        db.execute("INSERT INTO products VALUES (?,?)", (product, json.dumps({"name": name or product})))
        if job:
            db.execute("INSERT INTO jobs VALUES (?,?,0,?)", (job, product, status))
    with closing(autopilot.database()) as db, db:
        db.execute("INSERT INTO plans (product, minute, zone, enabled, last_day, note, weekday) VALUES (?,?,?,?,?,?,?)",
                   (product, minute, "America/Los_Angeles", row["enabled"], row["last_day"], row["note"], row["weekday"]))
        if job:
            db.execute("INSERT INTO runs VALUES (?,?,?)", (job, product, AT))


def test_looking_creates_nothing(owner, tmp_path):
    helpers = look()
    assert not any(tmp_path.rglob("*"))
    assert len(helpers) == len(today.HELPERS) and all(h["state"] != "unknown" for h in helpers.values())
    assert helpers["Posting"]["did"] == ["Nothing posted yet today."]
    assert helpers["Advertising agent"]["state"] == helpers["Guide writer"]["state"] == "rest"      # a Wednesday


def test_product_videos_made_failed_late_paused_and_still_to_come(owner):
    plan("a", 9 * 60, "j1", "ready", "Comic Book", last_day="2026-12-30")
    plan("b", 9 * 60, "j2", "failed", "Slippers", last_day="2026-12-30", note="The site restarted twice while making a video.")
    plan("h", 7 * 60, "j3", "legacy", "Cleared after posting", last_day="2026-12-30")
    plan("c", 10 * 60, name="Late one")
    plan("d", 17 * 60 + 30, name="Newspaper")
    plan("e", 8 * 60, name="Stopped one", enabled=0, note="Paused: Facebook did not confirm the last video.")
    plan("f", 8 * 60, name="His choice", enabled=0, note="Paused: you said yes to pausing it because nobody clicked through to the store.")
    plan("g", 8 * 60, name="Thursday one", weekday=3)
    found = look()["Product videos"]
    said = " ".join(found["did"] + found["problems"])
    assert found["state"] == "problem" and "Made the Comic Book video." in found["did"]
    assert "Made the Cleared after posting video." in found["did"]
    assert "Newspaper is due at 5:30 PM." in found["did"]
    assert len(found["problems"]) == 3 and "Slippers" in said and "Late one video was due at 10:00 AM" in said and "Stopped one" in said
    assert "His choice" not in said and "Thursday one" not in said


def test_posting_counts_today_only_and_never_hides_a_failure(owner):
    with closing(buffer_publisher.database()) as db, db:
        for number, (source, service, state, due) in enumerate((
                ("campaign", "tiktok", "published", AT), ("campaign", "twitter", "failed", AT),
                ("campaign", "tiktok", "failed", YESTERDAY), ("pinagent", "pinterest", "failed", AT))):
            db.execute("INSERT INTO posts (source, identifier, channel, service, due, state, title, problem) VALUES (?,?,?,?,?,?,?,?)",
                       (source, "p%d" % number, "c", service, due, state, "Video", "Too long"))
    with closing(facebook_publisher.database()) as db, db:
        db.execute("INSERT INTO reels (source, identifier, due, state, title) VALUES ('campaign','r',?,'check feed','Reel')", (AT,))
    found = look()["Posting"]
    assert found["did"] == ["Sent 1 to TikTok."] and found["state"] == "problem" and len(found["problems"]) == 2
    assert any("did not post to X. Too long" in line for line in found["problems"])
    assert any("may be live" in line for line in found["problems"])


def test_pins_blog_guides_comments_and_drive(owner):
    with closing(pinterest_agent.database()) as db, db:
        for number, state in enumerate(("published", "failed")):
            db.execute("INSERT INTO pin_agent_pins VALUES (?,?,?,?,?,?,?,?,?)",
                       ("pin%d" % number, "2026-12-30", number, "p", "t", "A pin", "l", "b", "made"))
            with closing(buffer_publisher.database()) as posts, posts:
                posts.execute("INSERT INTO posts (source, identifier, channel, service, due, state) VALUES ('pinagent',?,'c','pinterest',?,?)",
                              ("pin%d" % number, AT, state))
    with closing(auto_blog.database()) as db, db:
        db.execute("INSERT INTO auto_blog_days VALUES ('2026-12-30',NULL,'waiting','No post today: the allowance is used.',NULL,'x')")
    with closing(auto_guide.database()) as db, db:
        db.execute("INSERT INTO auto_guides VALUES ('file-1',NULL,'approved','You approved it.','2026-12-28T08:00-08:00',NULL)")
    with closing(comment_replies.database()) as db, db:
        db.execute("INSERT INTO settings VALUES ('last_run',?)", (str(AT),))
        db.execute("INSERT INTO comments VALUES ('youtube','1',?,'replied','Ann','Nice','Thanks','')", (AT,))
        db.execute("INSERT INTO comments VALUES ('youtube','2',?,'owner','Bob','Do you ship?','','')", (AT,))
    with closing(drive_backup.database()) as db, db:
        db.execute("INSERT INTO copies VALUES ('campaign','1','Video','saved',0,'','',?)", (AT,))
    helpers = look()
    assert helpers["Pinterest agent"]["did"] == ["Sent 1 of 3 picture pins."] and helpers["Pinterest agent"]["state"] == "problem"
    assert helpers["Blog writer"]["problems"] == ["No post today: the allowance is used."]
    assert "Payhip" in helpers["Guide writer"]["needs"][0]
    assert helpers["Comment answers"]["did"] == ["Checked. Answered 1 comment today."] and "Bob" in helpers["Comment answers"]["needs"][0]
    assert helpers["Google Drive copies"]["did"] == ["Saved 1 video to your Drive."]


def test_one_unreadable_record_does_not_take_the_screen_down(owner, tmp_path):
    (tmp_path / "campaigns").mkdir()
    (tmp_path / "campaigns" / "drive.sqlite").write_bytes(b"not a database, just some words" * 50)
    helpers = look()
    assert helpers["Google Drive copies"]["state"] == "unknown" and helpers["Posting"]["state"] == "waiting"


def test_the_same_agent_question_is_asked_once_and_one_answer_settles_it(owner):
    with closing(growth_youtube.database()) as db, db:
        scoreboard.tables(db)
        for week in (1, 2):
            scoreboard.propose(db, "agent-price-a-2026-%d" % week, "A gets clicks but no sales?", "Week %d" % week)
        scoreboard.propose(db, "drop-money", "Stop making money videos?", "x")
    questions = owner.get("/api/v1/scoreboard").json()["questions"]
    assert [q["detail"] for q in questions] == ["Week 2", "x"]
    after = owner.post("/api/v1/scoreboard/questions/%d" % questions[0]["id"], json={"answer": "no"}).json()
    assert [q["title"] for q in after["questions"]] == ["Stop making money videos?"]


def test_today_is_owner_only_on_the_hosted_site(monkeypatch, tmp_path):
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO_ACCESS_TOKEN", "s" * 40)
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    client = TestClient(server.app, base_url="https://trafficlift-pro.onrender.com")
    assert client.get("/api/v1/scoreboard/today").status_code == 401


def test_youtube_uploads_come_from_the_sealed_queue(owner, monkeypatch):
    from cryptography.fernet import Fernet
    from backend import publishing_store
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(publishing_store, "storage", today.studio.storage)
    for number, (state, at) in enumerate((("public", AT), ("needs_attention", AT), ("public", YESTERDAY))):
        publishing_store.create_job({"id": str(number), "state": state, "snapshot": {"title": "Clip %d" % number},
                                     "events": [{"at": at, "state": state}]}, str(number))
    found = look()["Posting"]
    assert found["did"] == ["Sent 1 to YouTube."] and "Clip 1" in found["problems"][0]
