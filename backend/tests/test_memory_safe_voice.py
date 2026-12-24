"""Videos use the Gemini voice when it works; a video cut off by a restart is tried once more. No network."""
from contextlib import closing

from backend import autopilot, gemini_media, photo_video


def test_gemini_voice_is_used_without_loading_the_local_voice(monkeypatch):
    monkeypatch.setattr(gemini_media, "speech", lambda lines, voice=None: (["clip"] * len(lines), 24000))
    monkeypatch.setattr(photo_video, "dependencies", lambda: (_ for _ in ()).throw(AssertionError("local voice loaded")))
    assert photo_video.narrate(["one", "two"]) == (["clip", "clip"], 24000)


def test_restart_retries_once_then_waits(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setattr(autopilot.threading, "Thread", lambda **k: type("T", (), {"start": lambda s: None, "is_alive": lambda s: True})())
    monkeypatch.setattr(autopilot.campaign_api.studio, "storage", lambda: tmp_path)
    (tmp_path / "campaigns").mkdir(exist_ok=True)
    monkeypatch.setattr(autopilot.campaign_api, "root", lambda: tmp_path / "campaigns")
    with closing(autopilot.database()) as db, db:
        db.execute("INSERT INTO plans(product, enabled, last_day, job, note) VALUES('p', 1, '2026-12-18', 'abc', 'Making today''s video…')")
    autopilot.worker = None
    autopilot.start()
    with closing(autopilot.database()) as db:
        row = db.execute("SELECT last_day, job, note FROM plans").fetchone()
    assert (row["last_day"], row["job"], row["note"]) == ("", "", autopilot.RETRYING)
    with closing(autopilot.database()) as db, db:
        db.execute("UPDATE plans SET job='def', last_day='2026-12-18'")
    autopilot.worker = None
    autopilot.start()
    with closing(autopilot.database()) as db:
        row = db.execute("SELECT last_day, job, note FROM plans").fetchone()
    assert row["last_day"] == "2026-12-18" and row["job"] == "" and "twice" in row["note"]


def test_a_shut_down_voice_model_falls_through_to_the_spare(monkeypatch):
    import numpy as np
    asked = []
    monkeypatch.setattr(gemini_media, "key", lambda: "k")
    monkeypatch.setenv("GEMINI_TTS_MODEL", "old-tts,new-tts")
    def ask(model, body, timeout):
        asked.append(model)
        return None if model == "old-tts" else ((np.ones(24000) * 3000).astype("<i2").tobytes(), "audio/L16")
    monkeypatch.setattr(gemini_media, "_ask", ask)
    clips, rate = gemini_media.speech(["one", "two"])
    assert len(clips) == 2 and asked == ["old-tts", "new-tts", "new-tts"]


def test_full_scale_gemini_voice_is_brought_down_below_clipping(monkeypatch):
    import numpy as np
    monkeypatch.setattr(gemini_media, "key", lambda: "k")
    loud = (np.sin(np.arange(24000) / 5) * 32767).astype("<i2").tobytes()
    monkeypatch.setattr(gemini_media, "_ask", lambda model, body, timeout: (loud, "audio/L16"))
    clips, rate = gemini_media.speech(["one"])
    assert float(np.abs(clips[0]).max()) <= 0.89 + 1e-6
