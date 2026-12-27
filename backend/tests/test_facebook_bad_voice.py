import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from backend import facebook_publisher as fb


def test_only_reels_from_the_bad_window_can_be_removed(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    start, end = fb.BAD_VOICE
    with fb.database() as db:
        for name, due, video in (("old", start - 1, "1"), ("bad", start + 60, "2"), ("new", end + 60, "3")):
            db.execute("INSERT INTO reels(source,identifier,due,state,title,video_id) VALUES('campaign',?,?,'published and tracked','t',?)",
                       (name, due, video))
    calls = []
    monkeypatch.setattr(fb, "api", lambda method, path, **k: calls.append((method, path)) or {"success": True})
    assert [r["video_id"] for r in fb.bad_voice_reels()] == ["2"]
    for other in ("1", "3", "me"):
        with pytest.raises(HTTPException):
            fb.remove_bad_voice(other)
    fb.remove_bad_voice("2")
    assert calls == [("DELETE", "2")] and not fb.bad_voice_reels()
