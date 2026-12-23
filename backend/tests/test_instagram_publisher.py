"""Instagram Reels go out once, with the posting key kept in private settings. No network."""
import json
import uuid
import zipfile
from datetime import datetime, timezone

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend import autopilot, campaign_api, campaign_editor, growth_api, growth_instagram
from backend import instagram_publisher as ig, pinterest_queue as pins
from backend.campaign_editor import digest

GRANT = {"id": "17841400000000000", "access_token": "ig-token"}


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("TRAFFICLIFT_PUBLIC_URL", "https://trafficlift.example/")
    monkeypatch.delenv("TRAFFICLIFT_HOSTED_VIDEO", raising=False)
    monkeypatch.setattr(ig.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(ig, "start", lambda: None)
    monkeypatch.delenv("INSTAGRAM_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("INSTAGRAM_ACCOUNT_ID", raising=False)
    ig.names.clear()
    ig.names[GRANT["id"]] = "laantab1"
    video = tmp_path / "video.mp4"
    video.write_bytes(b"approved video")
    return video


@pytest.fixture
def connect(monkeypatch):
    """Put the posting key and account number in the private settings."""
    def set_keys():
        monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", GRANT["access_token"])
        monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", GRANT["id"])
    return set_keys


def test_reel_is_fetched_by_private_address_published_and_tracked_once(site, connect, monkeypatch):
    connect()
    app = FastAPI()
    app.include_router(ig.router)
    client = TestClient(app)
    calls = []

    def fake_api(method, path, **kwargs):
        params = kwargs["params"]
        calls.append((method, path))
        if path == GRANT["id"] + "/media":
            assert params["media_type"] == "REELS" and params["caption"] == "A memory for Christmas."
            assert params["video_url"].startswith("https://trafficlift.example/api/v1/instagram/media/")
            # Instagram fetches the video now, while the Reel is being sent.
            fetched = client.get(params["video_url"].removeprefix("https://trafficlift.example"))
            assert fetched.status_code == 200 and fetched.content == b"approved video"
            fake_api.address = params["video_url"].removeprefix("https://trafficlift.example")
            return {"id": "container-1"}
        if path == "container-1":
            return {"status_code": "IN_PROGRESS" if calls.count(("GET", "container-1")) < 2 else "FINISHED"}
        if path == GRANT["id"] + "/media_publish":
            assert params["creation_id"] == "container-1"
            return {"id": "media-9"}
        assert path == "media-9"
        return {"permalink": "https://www.instagram.com/reel/abc123/"}
    monkeypatch.setattr(ig, "api", fake_api)

    ig.queue("campaign", "job-1", "Comic Book Creator", "A memory for Christmas.", site)
    ig.tick()
    assert calls.count(("POST", GRANT["id"] + "/media_publish")) == 1
    assert ig.status_for("campaign", "job-1") == "published and tracked"
    assert any(s["reference"] == "https://www.instagram.com/reel/abc123/" and s["platform"] == "Instagram"
               for s in ig.ad_results.overview()["subjects"])
    # The video address stops working once the Reel is done, and a guessed one never works.
    assert client.get(fake_api.address).status_code == 404
    assert client.get("/api/v1/instagram/media/" + "x" * 43 + ".mp4").status_code == 404
    # A published Reel is never queued twice.
    ig.queue("campaign", "job-1", "Comic Book Creator", "A memory for Christmas.", site)
    ig.tick()
    assert ig.status_for("campaign", "job-1") == "published and tracked"
    assert calls.count(("POST", GRANT["id"] + "/media_publish")) == 1


def test_a_video_instagram_rejects_fails_and_a_lost_confirmation_asks_for_a_look(site, connect, monkeypatch):
    connect()
    outcome = {}

    def fake_api(method, path, **kwargs):
        if path.endswith("/media"):
            return {"id": "c"}
        if path == "c":
            return {"status_code": outcome["container"]}
        raise ig.requests.ConnectionError("lost")
    monkeypatch.setattr(ig, "api", fake_api)

    outcome["container"] = "ERROR"
    ig.queue("campaign", "bad", "Video", "Caption.", site)
    ig.tick()
    assert ig.status_for("campaign", "bad") == "failed"          # nothing was posted; safe to try again
    site = site.with_name('slow.mp4')
    site.write_bytes(b'different slow video')
    outcome["container"] = "IN_PROGRESS"
    ig.queue("campaign", "slow", "Video", "Caption.", site)
    ig.tick()
    assert ig.status_for("campaign", "slow") == "failed"         # never became ready, so never published
    site = site.with_name('lost.mp4')
    site.write_bytes(b'different lost video')
    outcome["container"] = "FINISHED"
    ig.queue("campaign", "lost", "Video", "Caption.", site)
    ig.tick()
    assert ig.status_for("campaign", "lost") == "check profile"  # may be public: do not post it twice
    with ig.database() as db:
        assert not db.execute("SELECT COUNT(*) FROM reels WHERE token!=''").fetchone()[0]
    ig.queue("campaign", "bad", "Video", "Caption.", site)       # re-queuing a failed Reel tries again
    assert ig.status_for("campaign", "bad") == "scheduled"


def test_status_shows_the_account_only_when_the_key_and_number_are_both_set(site, connect, monkeypatch):
    app = FastAPI()
    app.include_router(ig.router)
    app.dependency_overrides[ig.owner] = lambda: None
    client = TestClient(app)
    assert client.get("/api/v1/instagram/status").json() == {"configured": False, "connected": False, "username": None}
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "ig-token")
    assert ig.account() is None                                    # a key without the account number is not enough
    monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", "not-a-number")
    assert ig.account() is None
    connect()
    assert client.get("/api/v1/instagram/status").json() == {"configured": True, "connected": True, "username": "laantab1"}
    monkeypatch.delenv("TRAFFICLIFT_PUBLIC_URL")                   # Instagram could not fetch the video
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    assert ig.account() is None


def test_the_posting_key_goes_to_facebooks_address_and_is_never_logged(site, connect, monkeypatch, caplog):
    connect()
    seen = {}

    class Refused:
        status_code = 400
        text = '{"error":{"message":"Unsupported post request"}}'

        def raise_for_status(self):
            raise ig.requests.HTTPError("400")

    def fake_request(method, url, params=None, **kwargs):
        seen.update(url=url, token=params["access_token"])
        return Refused()
    monkeypatch.setattr(ig.requests, "request", fake_request)
    with caplog.at_level("WARNING"), pytest.raises(ig.requests.HTTPError):
        ig.api("POST", GRANT["id"] + "/media", params={"media_type": "REELS"})
    assert seen["url"] == "https://graph.facebook.com/v26.0/" + GRANT["id"] + "/media" and seen["token"] == "ig-token"
    assert "Unsupported post request" in caplog.text and "ig-token" not in caplog.text


def test_one_finished_campaign_video_goes_out_once_and_only_when_verified(site, connect, tmp_path, monkeypatch):
    monkeypatch.setattr(campaign_api.studio, "storage", lambda: tmp_path)
    job = uuid.uuid4()
    with pytest.raises(HTTPException) as refused:
        ig.post_campaign(job)
    assert refused.value.status_code == 409 and "Connect" in refused.value.detail
    connect()
    folder = campaign_api.root() / job.hex
    folder.mkdir()
    (folder / "video.mp4").write_bytes(b"video")
    with zipfile.ZipFile(folder / "campaign.zip", "w") as archive:
        archive.writestr("instagram-reels.txt", "Your 9-year-old says they hate reading?\nLink in profile")
    with campaign_api.database() as db:
        db.execute("INSERT INTO products VALUES ('p1',?)", (json.dumps({"name": "Raising a Reader at 9"}),))
        db.execute("INSERT INTO jobs VALUES (?,?,?,?)", (job.hex, "p1", 0, "ready"))
    with pytest.raises(HTTPException) as unchecked:
        ig.post_campaign(job)
    assert "verified video" in unchecked.value.detail
    (folder / "editorial.json").write_text(json.dumps({"version": 1, "video": digest(folder / "video.mp4"),
                                                        "kit": digest(folder / "campaign.zip")}))
    assert ig.post_campaign(job) == {"state": "scheduled"} and ig.post_campaign(job) == {"state": "scheduled"}
    with ig.database() as db:
        rows = db.execute("SELECT title, description FROM reels WHERE source='campaign'").fetchall()
    assert len(rows) == 1 and rows[0]["title"] == "Raising a Reader at 9" and rows[0]["description"].endswith("keepitrealnow.com/shop")


def autopilot_setup(monkeypatch):
    monkeypatch.setattr(autopilot, "start", lambda: None)
    monkeypatch.setattr(pins, "boards", lambda: [{"id": "123", "name": "Books"}])
    monkeypatch.setattr(campaign_api, "build", lambda *a, **k: campaign_api.render_lock.release())


def test_instagram_only_autopilot_queues_a_reel_with_the_instagram_caption(site, connect, monkeypatch):
    autopilot_setup(monkeypatch)
    with pytest.raises(HTTPException):                               # not connected yet
        autopilot.save(autopilot.Plan(product="holiday", time="09:00", zone="America/Los_Angeles", enabled=True,
                                      pinterest=False, youtube=False, instagram=True))
    connect()
    after_nine = datetime(2026, 11, 26, 18, 30, tzinfo=timezone.utc)
    row = autopilot.save(autopilot.Plan(product="holiday", time="09:00", zone="America/Los_Angeles", enabled=True,
                                        pinterest=False, youtube=False, instagram=True), now=after_nine)[0]
    assert row["instagram"] and not row["facebook"] and not row["pinterest"] and not row["youtube"]
    tomorrow = datetime(2026, 11, 27, 17, 1, tzinfo=timezone.utc)
    autopilot.tick(tomorrow)
    with campaign_api.database() as db:
        job = db.execute("SELECT id FROM jobs").fetchone()[0]
    folder = campaign_api.root() / job
    (folder / "video.mp4").write_bytes(b"approved video")
    with zipfile.ZipFile(folder / "campaign.zip", "w") as archive:
        archive.writestr("cover-frame.jpg", b"cover")
        archive.writestr("instagram-reels.txt", "A memory for Christmas.\nLink in profile")
    campaign_editor.receipt(folder, 10, 4)
    with campaign_api.database() as db:
        db.execute("UPDATE jobs SET status='ready' WHERE id=?", (job,))
    autopilot.tick(tomorrow)
    with ig.database() as db:
        reel = db.execute("SELECT state,title,description FROM reels WHERE source='campaign' AND identifier=?",
                          (job,)).fetchone()
    assert reel["state"] == "scheduled" and reel["description"].startswith("A memory for Christmas.")
    assert "Instagram" in autopilot.plans()[0]["note"]
    # A Reel Instagram did not confirm pauses the plan instead of posting again.
    with ig.database() as db:
        db.execute("UPDATE reels SET state='check profile'")
        db.commit()
    autopilot.tick(tomorrow)
    plan = autopilot.plans()[0]
    assert not plan["enabled"] and "Instagram did not confirm" in plan["note"]


def test_plan_videos_reach_instagram_once_a_day_only_when_switched_on(site, connect, tmp_path, monkeypatch):
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    monkeypatch.setattr(growth_instagram.studio, "video_guard", lambda request: None)

    def video(day, body=b"plan video"):
        job = uuid.uuid4().hex
        folder = growth_api.root() / job
        folder.mkdir()
        (folder / "video.mp4").write_bytes(body)
        (folder / "editorial.json").write_text(json.dumps({"version": 1, "video": digest(folder / "video.mp4")}))
        with growth_api.database() as db:
            db.execute("INSERT INTO videos VALUES (?,?,?,?,?)", (job, day, "ready", "[]", "2026-11-27T09:00:00"))
        return job

    first = video(1)
    growth_instagram.after_video(1, first)                          # not connected
    assert ig.status_for("growth", first) is None and growth_instagram.read(None)["connected"] is False
    connect()
    growth_instagram.after_video(1, first)                          # connected, but auto is off
    assert ig.status_for("growth", first) is None
    growth_instagram.save(growth_instagram.Auto(auto=True), None)
    growth_instagram.after_video(1, first)
    assert ig.status_for("growth", first) == "scheduled"
    growth_instagram.after_video(1, video(1, b"a remake"))          # one Reel per plan day
    with ig.database() as db:
        rows = db.execute("SELECT description FROM reels WHERE source='growth'").fetchall()
    assert len(rows) == 1 and "Link in profile" in rows[0]["description"]
    page = growth_instagram.read(None)
    assert page["connected"] and page["auto"] and page["username"] == "laantab1"
    assert [(r["day"], r["video"], r["state"]) for r in page["reels"]] == [(1, first, "scheduled")]
    with pytest.raises(HTTPException):
        growth_instagram.post_now(growth_instagram.Day(day=1), None)   # already on its way
