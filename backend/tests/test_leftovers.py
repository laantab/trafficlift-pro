"""Only the working pieces of failed videos are cleared."""
from contextlib import closing

from backend import campaign_api, growth_api, leftovers


def test_only_failed_videos_lose_their_working_pieces(monkeypatch, tmp_path):
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    monkeypatch.setattr(campaign_api.studio, "storage", lambda: tmp_path)
    ids = {status: letter * 32 for status, letter in
           (("failed", "a"), ("ready", "b"), ("held", "c"), ("rendering", "d"))}
    with closing(growth_api.database()) as db, db:
        for status, job in ids.items():
            db.execute("INSERT INTO videos VALUES (?,?,?,?,?)", (job, None, status, "[]", "2026-12-26"))
    for job in ids.values():
        folder = growth_api.root() / job
        folder.mkdir()
        for name in ("part0.mp4", "overlay0.png", "video.mp4", "voice.wav", "parts", "photo0.jpg", "problem.txt"):
            (folder / name).write_bytes(b"x" * 10)
    assert leftovers.sweep() == 100
    for status in ("failed", "held"):
        assert {p.name for p in (growth_api.root() / ids[status]).iterdir()} == {"photo0.jpg", "problem.txt"}
    for status in ("ready", "rendering"):
        assert len(list((growth_api.root() / ids[status]).iterdir())) == 7
    assert leftovers.sweep() == 0


def test_nothing_is_cleared_while_a_video_is_being_made(monkeypatch, tmp_path):
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    assert campaign_api.render_lock.acquire(False)
    try:
        assert leftovers.sweep() == 0
    finally:
        campaign_api.render_lock.release()
    assert campaign_api.render_lock.acquire(False)
    campaign_api.render_lock.release()
