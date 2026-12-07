"""Instagram Reels go out once, through Instagram's own login. No network."""
import json
import time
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

GRANT = {"id": "17841400000000000", "username": "laantab1", "access_token": "ig-token",
         "expires_at": time.time() + 50 * 86400}


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("TRAFFICLIFT_PUBLIC_URL", "https://trafficlift.example/")
    monkeypatch.delenv("TRAFFICLIFT_HOSTED_VIDEO", raising=False)
    monkeypatch.setattr(ig.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(ig, "start", lambda: None)
    video = tmp_path / "video.mp4"
    video.write_bytes(b"approved video")
    return video


def test_reel_is_fetched_by_private_address_published_and_tracked_once(site, monkeypatch):
    ig.store.put("instagram", "owner", dict(GRANT))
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


def test_a_video_instagram_rejects_fails_and_a_lost_confirmation_asks_for_a_look(site, monkeypatch):
    ig.store.put("instagram", "owner", dict(GRANT))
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
    outcome["container"] = "IN_PROGRESS"
    ig.queue("campaign", "slow", "Video", "Caption.", site)
    ig.tick()
    assert ig.status_for("campaign", "slow") == "failed"         # never became ready, so never published
    outcome["container"] = "FINISHED"
    ig.queue("campaign", "lost", "Video", "Caption.", site)
    ig.tick()
    assert ig.status_for("campaign", "lost") == "check profile"  # may be public: do not post it twice
    with ig.database() as db:
        assert not db.execute("SELECT COUNT(*) FROM reels WHERE token!=''").fetchone()[0]
    ig.queue("campaign", "bad", "Video", "Caption.", site)       # re-queuing a failed Reel tries again
    assert ig.status_for("campaign", "bad") == "scheduled"


def test_owner_connects_with_instagram_login(site, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    monkeypatch.setenv("INSTAGRAM_APP_ID", "4321")
    monkeypatch.setenv("INSTAGRAM_APP_SECRET", "test-secret")

    class Response:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    def fake_post(url, data=None, **kwargs):
        assert url == ig.CODE_URL and data["code"] == "c" and data["grant_type"] == "authorization_code"
        assert data["redirect_uri"] == "https://testserver/api/v1/instagram/callback"
        return Response({"data": [{"access_token": "short-token", "user_id": "55", "permissions": "x"}]})

    def fake_get(url, params=None, **kwargs):
        if url == ig.LONG_URL:
            assert params["access_token"] == "short-token" and params["client_secret"] == "test-secret"
            return Response({"access_token": "long-token", "token_type": "bearer", "expires_in": 5184000})
        assert url == ig.API + "me" and params["access_token"] == "long-token"
        return Response({"user_id": "17841400000000000", "username": "laantab1"})
    monkeypatch.setattr(ig.requests, "post", fake_post)
    monkeypatch.setattr(ig.requests, "get", fake_get)

    app = FastAPI()
    app.include_router(ig.router)
    app.dependency_overrides[ig.owner] = lambda: None
    assert ig.account() is None
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/api/v1/instagram/status").json() == {"configured": True, "connected": False, "username": None}
        first = client.get("/api/v1/instagram/connect", follow_redirects=False)
        query = parse_qs(urlsplit(first.headers["location"]).query)
        assert first.status_code == 303 and first.headers["location"].startswith(ig.AUTH_URL)
        assert query["client_id"] == ["4321"] and "test-secret" not in first.headers["location"]
        assert query["scope"] == ["instagram_business_basic,instagram_business_content_publish"]
        assert client.get("/api/v1/instagram/callback", params={"state": "wrong", "code": "c"}).status_code == 400
        again = client.get("/api/v1/instagram/connect", follow_redirects=False)
        state = parse_qs(urlsplit(again.headers["location"]).query)["state"][0]
        done = client.get("/api/v1/instagram/callback", params={"state": state, "code": "c#_"}, follow_redirects=False)
        assert done.status_code == 303 and done.headers["location"] == "/owner?instagram=connected"
        assert client.get("/api/v1/instagram/status").json()["username"] == "laantab1"
    grant = ig.account()
    assert grant["id"] == "17841400000000000" and grant["access_token"] == "long-token"
    assert grant["expires_at"] > time.time() + 59 * 86400


def test_an_ageing_token_is_renewed_and_a_failed_renewal_keeps_the_old_one(site, monkeypatch):
    ig.store.put("instagram", "owner", {**GRANT, "expires_at": time.time() + 5 * 86400})

    class Renewed:
        def raise_for_status(self):
            pass

        def json(self):
            return {"access_token": "newer-token", "expires_in": 5184000}

    def refuse(url, **kwargs):
        raise ig.requests.ConnectionError("down")
    monkeypatch.setattr(ig.requests, "get", refuse)
    assert ig.fresh_account()["access_token"] == "ig-token"
    monkeypatch.setattr(ig.requests, "get", lambda url, **kwargs: Renewed())
    assert ig.fresh_account()["access_token"] == "newer-token"
    assert ig.account()["expires_at"] > time.time() + 59 * 86400
    monkeypatch.setattr(ig.requests, "get", refuse)                # fresh again: no renewal call is made
    assert ig.fresh_account()["access_token"] == "newer-token"


def test_one_finished_campaign_video_goes_out_once_and_only_when_verified(site, tmp_path, monkeypatch):
    monkeypatch.setattr(campaign_api.studio, "storage", lambda: tmp_path)
    job = uuid.uuid4()
    with pytest.raises(HTTPException) as refused:
        ig.post_campaign(job)
    assert refused.value.status_code == 409 and "Connect" in refused.value.detail
    ig.store.put("instagram", "owner", dict(GRANT))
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
    assert len(rows) == 1 and rows[0]["title"] == "Raising a Reader at 9" and rows[0]["description"].endswith("profile")


def autopilot_setup(monkeypatch):
    monkeypatch.setattr(autopilot, "start", lambda: None)
    monkeypatch.setattr(pins, "boards", lambda: [{"id": "123", "name": "Books"}])
    monkeypatch.setattr(campaign_api, "build", lambda *a, **k: campaign_api.render_lock.release())


def test_instagram_only_autopilot_queues_a_reel_with_the_instagram_caption(site, monkeypatch):
    autopilot_setup(monkeypatch)
    with pytest.raises(HTTPException):                               # not connected yet
        autopilot.save(autopilot.Plan(product="holiday", time="09:00", zone="America/Los_Angeles", enabled=True,
                                      pinterest=False, youtube=False, instagram=True))
    ig.store.put("instagram", "owner", dict(GRANT))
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


def test_plan_videos_reach_instagram_once_a_day_only_when_switched_on(site, tmp_path, monkeypatch):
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
    ig.store.put("instagram", "owner", dict(GRANT))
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
