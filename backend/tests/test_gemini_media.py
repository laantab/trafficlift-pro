import base64
from io import BytesIO

import numpy as np
from PIL import Image

from backend import gemini_media, pinterest_agent


class Reply:
    def __init__(self, status, payload):
        self.status_code, self._payload, self.text = status, payload, str(payload)

    def json(self):
        return self._payload


def inline(data, mime):
    return {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": mime,
                                                                   "data": base64.b64encode(data).decode()}}]}}]}


def png(color=(10, 120, 200), size=(400, 600)):
    out = BytesIO()
    Image.new("RGB", size, color).save(out, format="PNG")
    return out.getvalue()


def test_no_key_means_no_calls(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("httpx.post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("called")))
    assert gemini_media.background("a room") is None
    assert gemini_media.speech(["hello"]) is None


def test_switch_off(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("GEMINI_MEDIA", "off")
    assert gemini_media.key() == ""


def test_background_is_cropped_jpeg(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.delenv("GEMINI_MEDIA", raising=False)
    seen = {}

    def post(url, json, timeout, headers):
        seen.update(url=url, body=json, headers=headers)
        return Reply(200, inline(png(), "image/png"))
    monkeypatch.setattr("httpx.post", post)
    made = gemini_media.background("a cozy room")
    with Image.open(BytesIO(made)) as picture:
        assert picture.format == "JPEG" and picture.size == (1000, 1500)
    assert "no products" in seen["body"]["contents"][0]["parts"][0]["text"]
    assert seen["headers"]["x-goog-api-key"] == "k" and "key=" not in seen["url"]


def test_background_failure_returns_none(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr("httpx.post", lambda *a, **k: Reply(429, {"error": "quota"}))
    assert gemini_media.background("a room") is None


def test_speech_all_or_nothing(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    tone = (np.sin(np.arange(24000) / 10) * 12000).astype("<i2").tobytes()
    calls = []

    def post(url, json, timeout, headers):
        calls.append(1)
        return Reply(200, inline(tone, "audio/L16")) if len(calls) == 1 else Reply(500, {})
    monkeypatch.setattr("httpx.post", post)
    assert gemini_media.speech(["one", "two"]) is None

    monkeypatch.setattr("httpx.post", lambda *a, **k: Reply(200, inline(tone, "audio/L16")))
    clips, rate = gemini_media.speech(["one", "two"])
    assert rate == 24000 and len(clips) == 2 and clips[0].dtype == np.float32


def test_silent_clip_rejected(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr("httpx.post", lambda *a, **k: Reply(200, inline(bytes(48000), "audio/L16")))
    assert gemini_media.speech(["one"]) is None


def test_pin_keeps_real_photo_on_gemini_scene(monkeypatch, tmp_path):
    photo = tmp_path / "p.jpg"
    Image.new("RGB", (500, 500), (255, 0, 0)).save(photo)
    monkeypatch.setattr(pinterest_agent, "photos", lambda key: [photo])
    back = BytesIO()
    Image.new("RGB", (1000, 1500), (0, 0, 255)).save(back, format="JPEG")
    monkeypatch.setattr(gemini_media, "background", lambda prompt: back.getvalue())
    with Image.open(BytesIO(pinterest_agent.picture("x", "Headline", 0, "a room"))) as pin:
        assert pin.size == (1000, 1500)
        r, g, b = pin.getpixel((500, 925))      # the real product photo, untouched
        assert r > 200 and b < 60
        r, g, b = pin.getpixel((40, 925))       # the Gemini scene behind it
        assert b > 200 and r < 60


def test_pin_without_gemini_is_unchanged_plain(monkeypatch, tmp_path):
    photo = tmp_path / "p.jpg"
    Image.new("RGB", (500, 500), (255, 0, 0)).save(photo)
    monkeypatch.setattr(pinterest_agent, "photos", lambda key: [photo])
    monkeypatch.setattr(gemini_media, "background", lambda prompt: None)
    with Image.open(BytesIO(pinterest_agent.picture("x", "Headline", 0, "a room"))) as pin:
        assert pin.getpixel((40, 925)) == pinterest_agent.CREAM or sum(pin.getpixel((40, 925))) > 700


def test_scene_prompt_uses_season():
    assert "Christmas" in pinterest_agent.scene_prompt("gift", "christmas")
    assert "gift ideas" in pinterest_agent.scene_prompt("gift ideas", "")


def test_preview_is_owner_only_and_saves_nothing(monkeypatch, tmp_path):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    import backend.photo_video_api as pva
    app = FastAPI()
    app.include_router(pinterest_agent.router)
    client = TestClient(app)

    def guard(request):
        if request.headers.get("x-owner") != "yes":
            raise HTTPException(403)
    monkeypatch.setattr(pva, "video_guard", guard)
    assert client.get("/api/v1/pinterest-agent/preview.jpg").status_code == 403

    photo = tmp_path / "p.jpg"
    Image.new("RGB", (500, 500), (255, 0, 0)).save(photo)
    monkeypatch.setattr(pinterest_agent, "photos", lambda key: [photo])
    monkeypatch.setattr(pinterest_agent, "choose", lambda db, day: ("x", {"name": "X"}, ("t", "Headline", "gift", "", "gift")))
    monkeypatch.setattr(pinterest_agent, "database", lambda: __import__("sqlite3").connect(":memory:"))
    calls = []
    back = BytesIO()
    Image.new("RGB", (1000, 1500), (0, 0, 255)).save(back, format="JPEG")
    monkeypatch.setattr(gemini_media, "background", lambda prompt: calls.append(1) or back.getvalue())
    reply = client.get("/api/v1/pinterest-agent/preview.jpg", headers={"x-owner": "yes"})
    assert reply.status_code == 200 and reply.headers["x-gemini-background"] == "yes"
    assert len(calls) == 1      # one Gemini picture per preview, no second charge


def test_only_the_script_line_is_sent_to_the_voice(monkeypatch):
    import numpy as np
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.delenv("GEMINI_MEDIA", raising=False)
    sent = []
    monkeypatch.setattr(gemini_media, "_ask", lambda model, body, timeout: (
        sent.append(body["contents"][0]["parts"][0]["text"]), ((np.ones(24000) * 8000).astype("<i2").tobytes(), ""))[1])
    assert gemini_media.speech(["Watch this.", "Follow along."])
    assert sent == ["Watch this.", "Follow along."]
