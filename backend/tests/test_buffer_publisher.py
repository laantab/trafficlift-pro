"""Buffer posts go to Pinterest and X once, with the key kept in private settings. No network."""
import json
import zipfile

import pytest

from backend import buffer_publisher as bp, campaign_api

CHANNELS = [
    {"id": "pin1", "service": "pinterest", "name": "laantab1", "displayName": "laantab1",
     "isDisconnected": False, "isLocked": False,
     "metadata": {"boards": [{"serviceId": "111", "name": "Recipes"}, {"serviceId": "222", "name": "Educational Gifts for Kids"}]}},
    {"id": "x1", "service": "twitter", "name": "lonnie_bro15308", "displayName": "Lonnie Brown",
     "isDisconnected": False, "isLocked": False, "metadata": {}},
]


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("BUFFER_API_KEY", "buffer-test-key")
    monkeypatch.setattr(bp, "start", lambda: None)
    monkeypatch.setattr(bp.time, "sleep", lambda s: None)
    bp.cache.update(until=0, org="", channels=[])
    folder = campaign_api.root() / "job1"
    folder.mkdir(parents=True)
    (folder / "video.mp4").write_bytes(b"video")
    with zipfile.ZipFile(folder / "campaign.zip", "w") as archive:
        archive.writestr("facebook-reels.txt", "Your birthday made the news.\nI earn a commission through my link.\nhttps://x.example")
    monkeypatch.setattr(campaign_api, "counted", lambda product, channel: dict(product, destination="https://go.example/" + channel))
    return folder


def test_video_is_uploaded_once_and_shared_to_pinterest_and_x(site, monkeypatch):
    calls = []

    def fake_gql(query, variables=None):
        if "organizations" in query:
            return {"account": {"organizations": [{"id": "org1"}]}}
        if "channels" in query:
            return {"channels": CHANNELS}
        calls.append(variables["input"])
        return {"createPost": {"post": {"id": "p%d" % len(calls)}}}

    uploads = []

    class Reply:
        status_code = 201
        def raise_for_status(self): pass
        def json(self): return {"id": "asset1", "status": "ready"}

    def fake_post(url, data=None, headers=None, timeout=None):
        uploads.append(headers)
        assert headers["Authorization"] == "Bearer buffer-test-key" and data == b"video"
        return Reply()

    monkeypatch.setattr(bp, "gql", fake_gql)
    monkeypatch.setattr(bp.requests, "post", fake_post)
    sent = bp.queue_campaign("job1", "holiday", "Birthday Newspaper", when=0)
    assert sent == ["Pinterest", "X"]
    bp.tick()
    assert len(uploads) == 1
    pin = next(c for c in calls if c["channelId"] == "pin1")
    x = next(c for c in calls if c["channelId"] == "x1")
    assert pin["metadata"]["pinterest"]["boardServiceId"] == "222"
    assert pin["metadata"]["pinterest"]["url"] == "https://go.example/pinterest"
    assert x["mode"] == "shareNow" and x["assets"] == [{"video": {"id": "asset1"}}]
    assert x["text"].endswith("https://go.example/x") and "metadata" not in x
    assert {r["state"] for r in bp.recent()} == {"published"}
    # Queuing the same video again does not post it twice.
    bp.queue_campaign("job1", "holiday", "Birthday Newspaper", when=0)
    bp.tick()
    assert len(calls) == 2


def test_x_post_fits_the_limit():
    text = bp.x_text("word " * 100, "I earn a commission through my link. ", "https://go.example/x")
    assert len(text) - len("https://go.example/x") + bp.X_LINK <= bp.X_LIMIT


def test_failed_post_is_marked_and_can_be_retried(site, monkeypatch):
    def fake_gql(query, variables=None):
        if "organizations" in query:
            return {"account": {"organizations": [{"id": "org1"}]}}
        if "channels" in query:
            return {"channels": CHANNELS[1:]}
        return {"createPost": {"message": "Video too long"}}
    monkeypatch.setattr(bp, "gql", fake_gql)
    monkeypatch.setattr(bp, "upload", lambda path, org: "asset1")
    bp.queue_campaign("job1", "holiday", "Birthday Newspaper", when=0)
    bp.tick()
    row = bp.recent()[0]
    assert row["state"] == "failed" and "too long" in row["problem"]


def test_tiktok_post_is_labeled_ai_made_and_promotional(site, monkeypatch):
    calls = []
    tiktok = {"id": "tt1", "service": "tiktok", "name": "hammer2085", "displayName": "4your Good Health",
              "isDisconnected": False, "isLocked": False, "metadata": {}}
    def fake_gql(query, variables=None):
        if "organizations" in query:
            return {"account": {"organizations": [{"id": "org1"}]}}
        if "channels" in query:
            return {"channels": [tiktok]}
        calls.append(variables["input"])
        return {"createPost": {"post": {"id": "p1"}}}
    monkeypatch.setattr(bp, "gql", fake_gql)
    monkeypatch.setattr(bp, "upload", lambda path, org: "asset1")
    assert bp.queue_campaign("job1", "holiday", "Birthday Newspaper", when=0) == ["TikTok"]
    bp.tick()
    assert calls[0]["metadata"] == {"tiktok": {"isAiGenerated": True, "isBrandOrganic": True}}
    assert calls[0]["text"].startswith("Your birthday made the news.")
    assert "https://" not in calls[0]["text"] and calls[0]["text"].endswith("keepitrealnow.com/shop")


def test_tiktok_caption_drops_dead_links():
    text = bp.tiktok_caption("Hook line.\nTo get it, tap my name, then the link on my page.\nGuide: https://x.example/go")
    assert text == "Hook line.\n\nShop: keepitrealnow.com/shop"
    assert bp.tiktok_caption("Hook.", "Comic Book Creator").endswith("personalized-comic-book (also in my bio)")
