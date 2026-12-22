"""The owner's own commercial takes a turn in Autopilot on every network. No network calls."""
import json
import time
from datetime import datetime, timezone

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from backend import autopilot, buffer_publisher, campaign_api, drive_backup, instagram_publisher
from backend import facebook_publisher as fb
from backend import publishing_api, publishing_store as store, youtube_publisher

MEDIA, HASH = "a" * 64, "b" * 64


def at(day, hour=17):
    return datetime(2027, 1, day, hour, 1, tzinfo=timezone.utc)


def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(autopilot, "start", lambda: None)
    monkeypatch.setattr(fb, "page", lambda: {"id": "9", "name": "Page", "access_token": "t"})
    monkeypatch.setattr(instagram_publisher, "account", lambda: {"id": "8", "access_token": "t"})
    monkeypatch.setattr(youtube_publisher, "credentials", lambda *a, **k: {
        "channel_id": "UC1", "grant_id": "g", "channels": [{"id": "UC1", "title": "Mine"}]})
    monkeypatch.setattr(publishing_api, "inspect_media", lambda path: {"duration": 30})
    monkeypatch.setattr(buffer_publisher, "key", lambda: "k")
    monkeypatch.setattr(buffer_publisher, "start", lambda: None)
    monkeypatch.setattr(buffer_publisher, "channels", lambda fresh=False: ("o", [
        {"id": "x1", "service": "twitter"}, {"id": "t1", "service": "tiktok"},
        {"id": "p1", "service": "pinterest", "metadata": {"boards": [{"serviceId": "5", "name": "Parenting"}]}}]))
    made = []
    monkeypatch.setattr(campaign_api, "launch", lambda product, job, rotate=False: made.append(job))
    with campaign_api.database() as db:
        db.execute("INSERT INTO products VALUES('book',?)", (json.dumps({
            "name": "Parenting in a Digital Age", "destination": "https://www.amazon.com/dp/B0HT84WN6B",
            "feature": "A book", "prompt": "", "affiliate": True}),))
    folder = tmp_path / "publishing" / "media"
    folder.mkdir(parents=True)
    (folder / (HASH + ".mp4")).write_bytes(b"commercial")
    store.put("media", MEDIA, {"id": MEDIA, "media_hash": HASH, "product": {"id": "owner-book"}})
    return made


def plan():
    autopilot.save(autopilot.Plan(product="book", time="07:30", zone="America/Los_Angeles", enabled=True,
                                  pinterest=False, youtube=True, facebook=True, instagram=True), now=at(1, 8))


def ad(**extra):
    return autopilot.Commercial(**{"product": "book", "media": MEDIA, "title": "Is a phone at your dinner table?",
                                   "captions": ["First words.\nMore.", "Second words."], "synthetic": True, **extra})


def test_commercial_posts_everywhere_then_returns_a_week_later(tmp_path, monkeypatch):
    made = setup(tmp_path, monkeypatch)
    plan()
    autopilot.save_commercial(ad())
    autopilot.tick(at(1))
    autopilot.tick(at(1))
    assert not made                                             # it took the place of the new video
    note = autopilot.plans()[0]["note"]
    for network in ("your commercial", "YouTube", "Facebook", "Instagram", "TikTok", "X", "Pinterest"):
        assert network in note
    [short] = store.jobs()
    assert short["snapshot"]["synthetic_media"] and short["snapshot"]["title"] == "Is a phone at your dinner table?"
    with fb.database() as db:
        text = db.execute("SELECT description FROM reels").fetchone()[0]
    assert text.startswith("First words.") and "I earn a commission" in text and text.splitlines()[-1] == "https://www.amazon.com/dp/B0HT84WN6B"
    with buffer_publisher.database() as db:
        posts = {r["service"]: r["text"] for r in db.execute("SELECT * FROM posts")}
    assert set(posts) == {"twitter", "tiktok", "pinterest"} and "http" not in posts["tiktok"]
    assert posts["twitter"].startswith("First words.") and len(posts["twitter"]) < 280
    with drive_backup.database() as db:
        assert db.execute("SELECT state FROM copies").fetchone()[0] == "saved"

    monkeypatch.setattr(campaign_api, "launch", lambda product, job, rotate=False: made.append(job))
    autopilot.tick(at(2))
    assert len(made) == 1                                       # next day: a new video again
    autopilot.update("book", job="")
    autopilot.tick(at(8))
    autopilot.tick(at(8))
    assert len(made) == 1 and len(store.jobs()) == 1            # a week later: back, but not twice on YouTube
    with fb.database() as db:
        texts = [r[0] for r in db.execute("SELECT description FROM reels ORDER BY rowid")]
    assert len(texts) == 2 and texts[1].startswith("Second words.")
    row = autopilot.commercials()[0]
    assert row["uses"] == 2 and row["last_day"] == "2027-01-08" and autopilot.plans()[0]["enabled"]


def test_now_is_the_next_post_and_bad_requests_are_refused(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    with pytest.raises(HTTPException):
        autopilot.save_commercial(ad())                         # Autopilot is off
    plan()
    for wrong in ({"product": "holiday"}, {"media": "c" * 64}, {"captions": ["See https://x.com"]}):
        with pytest.raises(HTTPException):
            autopilot.save_commercial(ad(**wrong))
    autopilot.save_commercial(ad(now=True))
    with pytest.raises(HTTPException):
        autopilot.save_commercial(ad(now=True))                 # already on its way
    autopilot.tick()
    assert len(store.jobs()) == 1 and autopilot.commercials()[0]["uses"] == 1
    assert autopilot.remove_commercial("book") == []
