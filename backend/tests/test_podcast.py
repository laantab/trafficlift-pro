"""The Podcast page: one sound file becomes a feed episode, a website post, a YouTube video and short clips,
each only when the owner presses its button."""
import json
import subprocess
import time
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient

import trafficlift_pro as server
from backend import podcast, publishing_api
from backend import photo_video_api as studio
from backend.social_exports_api import _ffmpeg

NOTES = "Two hosts walk through what the research says about fasting and blood sugar."


@pytest.fixture
def owner(monkeypatch, tmp_path):
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    monkeypatch.delenv("TRAFFICLIFT_HOSTED_VIDEO", raising=False)
    monkeypatch.delenv("TRAFFICLIFT_WEBSITE_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://trafficlift-pro.onrender.com")
    monkeypatch.setattr(studio, "storage", lambda: tmp_path)
    return TestClient(server.app)


@pytest.fixture(scope="module")
def sound(tmp_path_factory):
    path = tmp_path_factory.mktemp("sound") / "overview.m4a"
    subprocess.run([_ffmpeg(), "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=200",
                    "-c:a", "aac", "-b:a", "64k", str(path)], check=True)
    return path.read_bytes()


def wait(owner, check, seconds=240):
    end = time.time() + seconds
    while time.time() < end:
        data = owner.get("/api/v1/podcast").json()
        if check(data["episodes"][0]):
            return data
        time.sleep(0.5)
    raise AssertionError("timed out")


def episode(owner, sound, title="Can Intermittent Fasting Improve Type 2 Diabetes?"):
    made = owner.post("/api/v1/podcast/episodes", json={"title": title, "description": NOTES, "ai_voices": True}).json()
    reply = owner.put("/api/v1/podcast/episodes/%s/sound" % made["id"], content=sound, headers={"Content-Type": "audio/x-m4a"})
    assert reply.status_code == 200, reply.text
    wait(owner, lambda ep: ep["status"] == "ready")
    return made["id"]


def test_episode_goes_into_the_feed_and_listen_page_only_when_asked(owner, sound):
    assert owner.get("/podcast-studio").status_code == 200
    eid = episode(owner, sound)
    data = owner.get("/api/v1/podcast").json()
    ep = data["episodes"][0]
    assert ep["length"] == "3:20" and data["feed"].endswith("/podcast/feed.xml")
    assert owner.get("/podcast/audio/%s.mp3" % eid).status_code == 404          # not out yet
    assert "<item>" not in owner.get("/podcast/feed.xml").text
    owner.post("/api/v1/podcast/episodes/%s/feed" % eid, json={})
    feed = owner.get("/podcast/feed.xml")
    root = ET.fromstring(feed.content)
    item = root.find("channel/item")
    assert item.find("title").text.startswith("Can Intermittent Fasting")
    enclosure = item.find("enclosure")
    assert enclosure.get("type") == "audio/mpeg" and int(enclosure.get("length")) > 1000
    assert podcast.AI_LINE in item.find("description").text
    ns = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
    assert root.find("channel/%simage" % ns).get("href").startswith("https://trafficlift-pro.onrender.com/podcast/cover.jpg")
    assert root.find("channel/%sowner/%semail" % (ns, ns)).text == "info@automatedmediagroup.com"
    audio = owner.get("/podcast/audio/%s.mp3" % eid, headers={"Range": "bytes=0-99"})
    assert audio.status_code == 206 and len(audio.content) == 100
    listen = owner.get("/podcast").text
    assert "Can Intermittent Fasting" in listen and "/podcast/audio/%s.mp3" % eid in listen
    cover = owner.get("/podcast/cover.jpg")
    assert cover.status_code == 200 and cover.content[:2] == b"\xff\xd8"
    # A published episode cannot be deleted by accident.
    assert owner.delete("/api/v1/podcast/episodes/%s" % eid).status_code == 409


def test_website_post_has_a_play_button_and_waits_for_the_feed(owner, sound, monkeypatch):
    eid = episode(owner, sound)
    monkeypatch.setenv("TRAFFICLIFT_WEBSITE_KEY", "k" * 40)
    sent = []

    class Reply:
        status_code = 201

        def json(self):
            return {"link": "https://keepitrealnow.com/podcast-can-intermittent-fasting/"}

    monkeypatch.setattr(podcast.requests, "post", lambda url, **kw: sent.append((url, kw)) or Reply())
    assert owner.post("/api/v1/podcast/episodes/%s/website" % eid, json={}).status_code == 409
    owner.post("/api/v1/podcast/episodes/%s/feed" % eid, json={})
    data = owner.post("/api/v1/podcast/episodes/%s/website" % eid, json={}).json()
    assert data["episodes"][0]["website"].endswith("/podcast-can-intermittent-fasting/")
    body = sent[0][1]["json"]
    assert body["slug"].startswith("podcast-can-intermittent-fasting") and len(body["content"]) >= 600
    assert '[audio mp3="https://trafficlift-pro.onrender.com/podcast/audio/%s.mp3"' % eid in body["content"]
    assert "free-email-updates" in body["content"] and "<img" in body["content"]
    assert owner.post("/api/v1/podcast/episodes/%s/website" % eid, json={}).status_code == 409


def test_youtube_video_and_clips_are_made_then_posted_on_the_owners_press(owner, sound, monkeypatch):
    eid = episode(owner, sound)
    owner.post("/api/v1/podcast/episodes/%s/video" % eid, json={})
    owner.post("/api/v1/podcast/episodes/%s/clips" % eid, json={})
    data = wait(owner, lambda ep: ep["video"] == "ready" and ep["clips"] and not any(c["state"] == "making" for c in ep["clips"]))
    ep = data["episodes"][0]
    assert [c["n"] for c in ep["clips"]] == [1, 2, 3] and all(c["state"] == "ready" for c in ep["clips"])
    folder = studio.storage() / "podcast" / eid
    probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(folder / "video.mp4")],
                                      capture_output=True, text=True, check=True).stdout)
    assert probe["streams"][0]["width"] == 1280
    for n in (1, 2, 3):
        info = publishing_api.inspect_media(folder / ("clip-%d.mp4" % n))   # the same check every Short passes
        assert info["width"] == 1080 and info["duration"] <= 58.5
    assert owner.get("/api/v1/podcast/episodes/%s/clip-1.mp4" % eid).status_code == 200
    assert owner.get("/api/v1/podcast/episodes/%s/secret.txt" % eid).status_code == 404

    queued = []
    monkeypatch.setattr(podcast, "queue_youtube", lambda *a: queued.append(a) or "job%d" % len(queued))
    monkeypatch.setattr(podcast, "youtube_state", lambda job: {"state": "queued"} if job else None)
    from backend import buffer_publisher
    monkeypatch.setattr(buffer_publisher, "channels", lambda fresh=False: ("org", [
        {"id": "t1", "service": "tiktok"}, {"id": "x1", "service": "twitter"}]))
    monkeypatch.setattr(buffer_publisher, "start", lambda: None)
    assert owner.post("/api/v1/podcast/episodes/%s/youtube" % eid, json={"channel": "tips"}).status_code == 422  # must confirm
    owner.post("/api/v1/podcast/episodes/%s/youtube" % eid, json={"channel": "tips", "confirm": True})
    assert queued[0][5] is False and queued[0][2].endswith("| Keep It Real Now Podcast")
    data = owner.post("/api/v1/podcast/episodes/%s/clips/1/post" % eid, json={"channel": "tips", "confirm": True}).json()
    clip = data["episodes"][0]["clips"][0]
    assert clip["buffer"] == ["TikTok", "X"] and queued[1][5] is True
    assert owner.post("/api/v1/podcast/episodes/%s/clips/1/post" % eid, json={"confirm": True}).status_code == 409
    with buffer_publisher.database() as db:
        rows = db.execute("SELECT service, text FROM posts WHERE source='podcast'").fetchall()
    assert {row[0] for row in rows} == {"tiktok", "twitter"}
    # Once a clip is out, the clips are not remade.
    assert owner.post("/api/v1/podcast/episodes/%s/clips" % eid, json={}).status_code == 409


def test_gemini_moments_are_kept_only_when_usable():
    found = podcast.clean_moments([
        {"start": 10, "end": 50, "headline": "Fasting and insulin", "caption": "x"},
        {"start": 30, "end": 70, "headline": "Overlaps the first"},
        {"start": 100, "end": 105, "headline": "Too short"},
        {"start": 150, "end": 400, "headline": "Too long gets trimmed"},
        {"start": "bad"}], 600)
    assert [(m["start"], m["end"]) for m in found] == [(10, 50), (150, 208)]


def test_cover_must_be_big_enough_and_show_details_save(owner):
    from io import BytesIO
    from PIL import Image
    small = BytesIO()
    Image.new("RGB", (800, 800), "red").save(small, "PNG")
    assert owner.put("/api/v1/podcast/cover", content=small.getvalue(), headers={"Content-Type": "image/png"}).status_code == 422
    big = BytesIO()
    Image.new("RGB", (1600, 1500), "red").save(big, "JPEG")
    assert owner.put("/api/v1/podcast/cover", content=big.getvalue(), headers={"Content-Type": "image/jpeg"}).status_code == 200
    data = owner.post("/api/v1/podcast/show", json={
        "title": "Keep It Real Now Podcast", "author": "Lonnie Brown", "email": "info@automatedmediagroup.com",
        "description": "Plain talk on health, family and getting ahead.", "category": "Self-Improvement",
        "spotify": "https://open.spotify.com/show/abc", "apple": ""}).json()
    assert data["show"]["category"] == "Self-Improvement"
    assert 'text="Education"><itunes:category text="Self-Improvement"' in owner.get("/podcast/feed.xml").text
    assert "open.spotify.com/show/abc" in owner.get("/podcast").text


def test_episode_made_from_a_written_script(owner, monkeypatch):
    from backend import gemini_media
    calls = []
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    def fake_ask(model, body, timeout):
        calls.append(body["generationConfig"]["speechConfig"])
        return b"\x10\x00" * 24000 * 20, "audio/L16;rate=24000"   # 20 seconds of quiet sound per part
    monkeypatch.setattr(gemini_media, "_ask", fake_ask)
    script = "# Title\n\n" + "\n".join("**DANA:** %s\n\n**MARCUS:** %s" % ("word " * 60, "word " * 60) for _ in range(6))
    made = owner.post("/api/v1/podcast/episodes", json={"title": "AI Is Changing the Economy", "description": NOTES}).json()
    assert owner.post("/api/v1/podcast/episodes/%s/script" % made["id"], json={"script": "no speakers here " * 20}).status_code == 422
    reply = owner.post("/api/v1/podcast/episodes/%s/script" % made["id"], json={"script": script})
    assert reply.status_code == 200, reply.text
    data = wait(owner, lambda ep: ep["status"] in ("ready", "failed"))
    ep = data["episodes"][0]
    assert ep["status"] == "ready", ep
    assert len(calls) == 2   # 720 words split into two Gemini calls
    names = [c["speaker"] for c in calls[0]["multiSpeakerVoiceConfig"]["speakerVoiceConfigs"]]
    assert names == ["Dana", "Marcus"]
    assert ep["seconds"] > 30


def test_script_lines_skip_headings_and_notes():
    lines = podcast.script_lines("## Segment 1\n**DANA:** Hi there.\nNote: read slowly\nMARCUS: Hello!\n*plain text*")
    assert lines[0] == ("Dana", "Hi there.") and lines[-1] == ("Marcus", "Hello!")


def test_jobs_cut_off_by_a_server_restart_can_be_started_again(owner, sound, monkeypatch):
    eid = episode(owner, sound)
    # The database still says "making" but no job is alive, as after a restart or an out-of-memory kill.
    podcast.update(eid, video="making", clips=json.dumps([{"n": 0, "state": "making"}]))
    podcast.running.discard((eid, "video"))
    podcast.running.discard((eid, "clips"))
    shown = owner.get("/api/v1/podcast").json()["episodes"][0]
    assert shown["video"] == "failed" and shown["clips"][0]["state"] == "failed"
    started = []
    monkeypatch.setattr(podcast, "background", lambda target, *args, kind="": started.append(kind))
    assert owner.post("/api/v1/podcast/episodes/%s/video" % eid).status_code == 200
    assert owner.post("/api/v1/podcast/episodes/%s/clips" % eid).status_code == 200
    assert started == ["video", "clips"]
    # While a job is alive, a second press is still refused.
    podcast.running.add((eid, "video"))
    try:
        assert owner.post("/api/v1/podcast/episodes/%s/video" % eid).status_code == 409
    finally:
        podcast.running.discard((eid, "video"))


def test_whole_episode_can_be_posted_again_to_another_channel(owner, sound, monkeypatch):
    eid = episode(owner, sound)
    owner.post("/api/v1/podcast/episodes/%s/video" % eid, json={})
    wait(owner, lambda ep: ep["video"] == "ready")
    queued = []
    monkeypatch.setattr(podcast, "queue_youtube", lambda *a: queued.append(a) or "job%d" % len(queued))
    monkeypatch.setattr(podcast, "youtube_state", lambda job: {"state": "queued"} if job else None)
    url = "/api/v1/podcast/episodes/%s/youtube" % eid
    assert owner.post(url, json={"channel": "owner", "confirm": True}).status_code == 200
    assert owner.post(url, json={"channel": "tips", "confirm": True}).status_code == 409
    assert owner.post(url, json={"channel": "tips", "confirm": True, "again": True}).status_code == 200
    assert [a[4] for a in queued] == ["owner", "tips"]
