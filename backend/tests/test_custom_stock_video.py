"""A one-off stock video for a product: saved for the owner, never posted by itself."""
import uuid
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import trafficlift_pro as server
from backend import growth_api, stock_media

BODY = {"name": "The Day I Was Born Newspaper", "destination": "https://laantab.github.io/day-I-was-born-newspaper/",
        "feature": "A front page from the day they were born", "cover_text": "The gift they keep",
        "searches": ["giving gift surprise", "grandmother smiling",
                     "https://keepitrealnow.com/wp-content/uploads/2026/12/newspaper.jpg", "family hug"],
        "lines": ["What do you give someone who has everything?", "Hand them a front page from the day they were born.",
                  "Type a name and a birth date, then print it at home.",
                  "Make The Day I Was Born Newspaper tonight. The link is with this video."]}


@pytest.fixture
def owner(monkeypatch, tmp_path):
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    monkeypatch.delenv("TRAFFICLIFT_HOSTED_VIDEO", raising=False)
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setenv("PEXELS_API_KEY", "k" * 40)
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    return TestClient(server.app)


def test_custom_video_starts_once_and_is_not_a_plan_day(owner, monkeypatch):
    started = []
    monkeypatch.setattr(growth_api, "build_stock", lambda job, product, searches, lines: (
        started.append((product, searches, lines)), growth_api.render_lock.release()))
    request = str(uuid.uuid4())
    first = owner.post("/api/v1/growth/custom-videos", json={**BODY, "request_id": request})
    assert first.status_code == 202
    for _ in range(50):
        if started:
            break
        import time
        time.sleep(.02)
    assert started[0][0]["name"] == BODY["name"] and started[0][0]["affiliate"] is False and started[0][1][2].startswith("https://")
    assert owner.post("/api/v1/growth/custom-videos", json={**BODY, "request_id": request}).json() == first.json()
    assert len(started) == 1
    with closing(growth_api.database()) as db:
        assert db.execute("SELECT day FROM videos WHERE id=?", (first.json()["id"],)).fetchone()["day"] is None
    assert owner.get("/api/v1/growth/videos/" + request).json()["day"] is None
    room = owner.get("/api/v1/growth/capacity").json()
    assert (room["limit"], room["used"]) == (3, 0) and room["free_mb"] >= 0
    assert owner.get("/pin-relay").status_code == 200
    assert owner.post("/api/v1/growth/custom-videos", json={**BODY, "request_id": str(uuid.uuid4()),
                                                            "destination": "http://plain.example/x"}).status_code == 422
    assert owner.post("/api/v1/growth/custom-videos", json={**BODY, "request_id": str(uuid.uuid4()),
                                                            "searches": BODY["searches"][:3]}).status_code == 422


@pytest.mark.parametrize("url", ["https://evil.example/wp-content/uploads/a.jpg",
                                 "https://keepitrealnow.com/wp-content/uploads/../../wp-config.php",
                                 "https://keepitrealnow.com/wp-content/uploads/a.jpg?x=1",
                                 "https://keepitrealnow.com/wp-admin/a.jpg"])
def test_only_pictures_from_the_website_media_library_are_fetched(url, tmp_path, monkeypatch):
    monkeypatch.setattr(stock_media.requests, "get", lambda *a, **k: pytest.fail("must not be fetched"))
    with pytest.raises(LookupError):
        stock_media.own_image(url, tmp_path / "x.jpg")


def test_custom_video_is_owner_only_on_the_hosted_site(monkeypatch, tmp_path):
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO_ACCESS_TOKEN", "s" * 40)
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    client = TestClient(server.app, base_url="https://trafficlift-pro.onrender.com")
    assert client.post("/api/v1/growth/custom-videos", json={**BODY, "request_id": str(uuid.uuid4())}).status_code == 401
    assert client.get("/api/v1/growth/capacity").status_code == 401
    assert client.get("/pin-relay").status_code == 200       # the page holds nothing; the video it reads stays owner-only
    assert client.get("/api/v1/growth/videos/%s/video" % uuid.uuid4()).status_code == 401
