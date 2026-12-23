from cryptography.fernet import Fernet

from backend import facebook_publisher as fb


def test_queue_publish_and_track_once(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    video = tmp_path / "video.mp4"
    video.write_bytes(b"approved video")
    fb.store.put("facebook", "owner", {"id": "999", "name": "Intelligent innovation solutions",
                 "access_token": "page-token"})
    created = []

    def fake_api(method, path, **kwargs):
        if path == "999/video_reels" and kwargs["params"]["upload_phase"] == "start":
            return {"video_id": "8", "upload_url": "https://rupload.facebook.com/video-upload/v21.0/8"}
        if path == "8":
            # As Facebook behaves: nothing is "ready" until after the finish call.
            if not created:
                return {"status": {"video_status": "upload_complete", "uploading_phase": {"status": "complete"},
                                   "processing_phase": {"status": "not_started"}}}
            return {"status": {"video_status": "ready", "publishing_phase": {"status": "complete"}}}
        assert path == "999/video_reels" and kwargs["params"]["upload_phase"] == "finish"
        created.append(kwargs["params"])
        return {"success": True}
    monkeypatch.setattr(fb, "api", fake_api)

    class Success:
        def raise_for_status(self):
            pass
    monkeypatch.setattr(fb.requests, "post", lambda *a, **k: Success())

    fb.queue("campaign", "job-1", "Comic Book Creator", "A memory for Christmas.", video)
    fb.tick()
    assert len(created) == 1 and created[0]["description"] == "A memory for Christmas."
    with fb.database() as db:
        assert db.execute("SELECT state FROM reels WHERE source='campaign' AND identifier='job-1'").fetchone()[0] == \
            "published and tracked"
    assert any(s["reference"].endswith("/8") for s in fb.ad_results.overview()["subjects"])
    # A published Reel is never queued twice.
    fb.queue("campaign", "job-1", "Comic Book Creator", "A memory for Christmas.", video)
    assert fb.status_for("campaign", "job-1") == "published and tracked"


def test_rejected_reel_is_flagged_and_slow_processing_is_not(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(fb.time, "sleep", lambda seconds: None)
    video = tmp_path / "video.mp4"
    video.write_bytes(b"approved video")
    fb.store.put("facebook", "owner", {"id": "999", "name": "Keep It Real Now", "access_token": "page-token"})
    after_finish = {}

    def fake_api(method, path, **kwargs):
        if path == "999/video_reels":
            return {"video_id": "8", "upload_url": "https://rupload.facebook.com/video-upload/v21.0/8", "success": True}
        return {"status": after_finish if kwargs["params"] else {}}
    monkeypatch.setattr(fb, "api", fake_api)

    class Success:
        def raise_for_status(self):
            pass
    monkeypatch.setattr(fb.requests, "post", lambda *a, **k: Success())

    after_finish.update({"video_status": "processing", "processing_phase": {"status": "in_progress"}})
    fb.queue("campaign", "slow", "Comic Book Creator", "Caption.", video)
    fb.tick()
    assert fb.status_for("campaign", "slow") == "published and tracked"

    video = video.with_name('rejected.mp4')
    video.write_bytes(b'different rejected video')
    after_finish.clear()
    after_finish.update({"video_status": "processing", "processing_phase": {"status": "error"}})
    fb.queue("campaign", "bad", "Comic Book Creator", "Caption.", video)
    fb.tick()
    assert fb.status_for("campaign", "bad") == "check feed"


def test_owner_connects_and_selects_page(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from urllib.parse import parse_qs, urlsplit
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("FACEBOOK_APP_ID", "1234")
    monkeypatch.setenv("FACEBOOK_APP_SECRET", "test-secret")
    monkeypatch.setattr(fb, "start", lambda: None)

    class Response:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    def fake_get(url, params=None, **kwargs):
        if url == fb.API + "oauth/access_token" and params.get("code") == "c":
            return Response({"access_token": "short-token"})
        if url == fb.API + "oauth/access_token" and params.get("fb_exchange_token") == "short-token":
            return Response({"access_token": "long-token"})
        if url == fb.API + "me/accounts":
            assert params["access_token"] == "long-token"
            return Response({"data": [{"id": "999", "name": "Intelligent innovation solutions", "access_token": "page-token"},
                                      {"id": "111", "name": "Mt Zion Baptist Church", "access_token": "other-token"}]})
        if url == fb.API + "me/permissions":
            resp = Response({"data": [{"permission": "pages_manage_posts", "status": "granted"}]})
            resp.status_code = 200
            return resp
        raise AssertionError(url)
    monkeypatch.setattr(fb.requests, "get", fake_get)

    app = FastAPI()
    app.include_router(fb.router)
    app.dependency_overrides[fb.owner] = lambda: None
    assert fb.page() is None
    with TestClient(app, base_url="https://testserver") as client:
        first = client.get("/api/v1/facebook/connect", follow_redirects=False)
        query = parse_qs(urlsplit(first.headers["location"]).query)
        assert first.status_code == 303 and query["client_id"] == ["1234"]
        assert "pages_manage_posts" in query["scope"][0] and "test-secret" not in first.headers["location"]
        assert query["redirect_uri"] == ["https://testserver/api/v1/facebook/callback"]
        state = query["state"][0]
        assert client.get("/api/v1/facebook/callback", params={"state": "wrong", "code": "c"}).status_code == 400
        again = client.get("/api/v1/facebook/connect", follow_redirects=False)
        state = parse_qs(urlsplit(again.headers["location"]).query)["state"][0]
        done = client.get("/api/v1/facebook/callback", params={"state": state, "code": "c"}, follow_redirects=False)
        assert done.status_code == 303 and done.headers["location"] == "/owner?facebook=choose-page"
        choices = client.get("/api/v1/facebook/status").json()["choices"]
        assert {c["id"] for c in choices} == {"999", "111"}
        picked = client.post("/api/v1/facebook/page", json={"page_id": "999"})
        assert picked.status_code == 200 and picked.json()["page_name"] == "Intelligent innovation solutions"
    assert fb.page() == {"id": "999", "name": "Intelligent innovation solutions", "access_token": "page-token", "scopes": ["pages_manage_posts"]}


def test_one_finished_campaign_video_goes_to_the_page_once_and_only_when_verified(tmp_path, monkeypatch):
    import json
    import uuid
    import zipfile
    from fastapi import HTTPException
    import pytest
    from backend import campaign_api, campaign_editor
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(campaign_api.studio, "storage", lambda: tmp_path)
    job = uuid.uuid4()
    with pytest.raises(HTTPException) as refused:
        fb.post_campaign(job)
    assert refused.value.status_code == 409 and "Connect" in refused.value.detail            # no Page yet
    fb.store.put("facebook", "owner", {"id": "999", "name": "Keep It Real Now", "access_token": "page-token"})
    folder = campaign_api.root() / job.hex
    folder.mkdir()
    (folder / "video.mp4").write_bytes(b"video")
    with zipfile.ZipFile(folder / "campaign.zip", "w") as archive:
        archive.writestr("facebook-reels.txt", "Your 9-year-old says they hate reading?\nhttps://payhip.com/b/abcde")
    with campaign_api.database() as db:
        db.execute("INSERT INTO products VALUES ('p1',?)", (json.dumps({"name": "Raising a Reader at 9"}),))
        db.execute("INSERT INTO jobs VALUES (?,?,?,?)", (job.hex, "p1", 0, "ready"))
    with pytest.raises(HTTPException) as unchecked:
        fb.post_campaign(job)
    assert "verified video" in unchecked.value.detail                                         # the editor has not signed it
    (folder / "editorial.json").write_text(json.dumps({"version": 1, "video": campaign_editor.digest(folder / "video.mp4"),
                                                        "kit": campaign_editor.digest(folder / "campaign.zip")}))
    assert fb.post_campaign(job) == {"state": "scheduled"} and fb.post_campaign(job) == {"state": "scheduled"}
    with fb.database() as db:
        rows = db.execute("SELECT title, description FROM reels WHERE source='campaign'").fetchall()
    assert len(rows) == 1 and rows[0]["title"] == "Raising a Reader at 9" and rows[0]["description"].endswith("/b/abcde")
