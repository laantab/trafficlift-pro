"""Finished videos are copied to Google Drive once, with captions. No network."""
import json
import os
import time
import zipfile
from contextlib import closing

import pytest
from cryptography.fernet import Fernet

from backend import campaign_api, drive_backup as drive, growth_api, publishing_store as store


class Reply:
    def __init__(self, status=200, body=None, location=""):
        self.status_code, self._body = status, body or {}
        self.headers = {"Location": location} if location else {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(drive.youtube, "oauth_config", lambda: {"client_id": "c", "client_secret": "s",
                                                                "redirect_uri": "https://x/api/v1/publishing/youtube/callback"})
    store.put("drive", "owner", {"access_token": "a", "refresh_token": "r", "expires_at": time.time() + 3600,
                                 "connected_at": time.time() - 60, "folder_id": "", "problem": ""})
    with campaign_api.database() as db:
        db.execute("INSERT INTO products VALUES('maya', ?)", (json.dumps({"name": "Maya and the Missing Moon"}),))
        db.execute("INSERT INTO jobs VALUES('job1','maya',0,'ready')")
        db.execute("INSERT INTO jobs VALUES('job2','maya',1,'failed')")
    folder = campaign_api.root() / "job1"
    folder.mkdir()
    (folder / "video.mp4").write_bytes(b"video")
    with zipfile.ZipFile(folder / "campaign.zip", "w") as archive:
        archive.writestr("facebook-reels.txt", "A caption")
    return tmp_path


def fake_google(calls, fail_parent=False):
    def call(method, url, **kwargs):
        calls.append((method, url, kwargs.get("json"), kwargs.get("data")))
        if url == drive.FILES and method == "POST":
            if fail_parent and kwargs["json"].get("parents"):
                return Reply(404)
            return Reply(200, {"id": "folder1"})
        if url == drive.UPLOAD:
            return Reply(200, location="https://www.googleapis.com/upload/drive/v3/files?upload_id=" + str(len(calls)))
        if method == "PUT":
            return Reply(200, {"id": "file" + str(len(calls))})
        return Reply(200, {"id": "folder1", "trashed": False})
    return call


def test_ready_video_and_captions_are_saved_once(site, monkeypatch):
    calls = []
    monkeypatch.setattr(drive.youtube, "call", fake_google(calls))
    drive.tick()
    uploads = [c for c in calls if c[1] == drive.UPLOAD]
    assert [u[2]["name"].endswith(".mp4") for u in uploads] == [True, False]
    assert "Maya and the Missing Moon" in uploads[0][2]["name"]
    assert uploads[0][2]["parents"] == ["folder1"]
    assert b"A caption" in [c for c in calls if c[0] == "PUT"][1][3]
    assert store.get("drive", "owner")["folder_id"] == "folder1"
    calls.clear()
    drive.tick()
    assert not [c for c in calls if c[1] == drive.UPLOAD]  # Nothing is uploaded twice.


def test_older_videos_are_copied_too(site, monkeypatch):
    calls = []
    monkeypatch.setattr(drive.youtube, "call", fake_google(calls))
    os.utime(campaign_api.root() / "job1" / "video.mp4", (1, 1))
    drive.tick()
    assert [c for c in calls if c[1] == drive.UPLOAD]


def test_tip_videos_are_copied_and_the_same_bytes_only_once(site, monkeypatch):
    calls = []
    monkeypatch.setattr(drive.youtube, "call", fake_google(calls))
    with closing(growth_api.database()) as db, db:
        db.execute("INSERT INTO videos VALUES('tip1',1,'ready','[]','')")
        db.execute("INSERT INTO videos VALUES('tip2',NULL,'ready','[]','')")
    for tip, data in (("tip1", b"video"), ("tip2", b"other")):        # tip1 has the same bytes as job1
        (growth_api.root() / tip).mkdir()
        (growth_api.root() / tip / "video.mp4").write_bytes(data)
    drive.tick()
    assert len([c for c in calls if c[1] == drive.UPLOAD and c[2]["name"].endswith(".mp4")]) == 2
    with closing(drive.database()) as db:
        rows = {r["identifier"]: r for r in db.execute("SELECT * FROM copies")}
    assert {r["state"] for r in rows.values()} == {"saved"} and set(rows) == {"job1", "tip1", "tip2"}
    assert rows["job1"]["file_id"] == rows["tip1"]["file_id"] != rows["tip2"]["file_id"]


def test_no_access_to_chosen_parent_falls_back_to_my_drive(site, monkeypatch):
    calls = []
    monkeypatch.setenv("TRAFFICLIFT_DRIVE_PARENT_ID", "parent1")
    monkeypatch.setattr(drive.youtube, "call", fake_google(calls, fail_parent=True))
    drive.tick()
    folders = [c[2] for c in calls if c[1] == drive.FILES and c[0] == "POST"]
    assert folders[0]["parents"] == ["parent1"] and "parents" not in folders[1]


def test_drive_api_off_is_reported_and_retried_a_few_times(site, monkeypatch):
    def refused(method, url, **kwargs):
        return Reply(403, {"error": {"errors": [{"reason": "accessNotConfigured"}]}})
    monkeypatch.setattr(drive.youtube, "call", refused)
    for _ in range(5):
        drive.tick()
    with drive.database() as db:
        row = db.execute("SELECT state, tries FROM copies").fetchone()
    assert tuple(row) == ("failed", drive.MAX_TRIES)
    assert "Drive API is turned off" in store.get("drive", "owner")["problem"]


def test_not_connected_does_nothing(site, monkeypatch):
    store.pop("drive", "owner")
    monkeypatch.setattr(drive.youtube, "call", lambda *a, **k: pytest.fail("no Google calls"))
    drive.tick()


def test_owner_uploaded_video_is_saved_with_its_product_name(site, monkeypatch):
    calls = []
    monkeypatch.setattr(drive.youtube, "call", fake_google(calls))
    media = site / "publishing" / "media"
    media.mkdir(parents=True, exist_ok=True)
    (media / "abc.mp4").write_bytes(b"own video")
    store.put("media", "up1", {"id": "up1", "media_hash": "abc", "product": {"title": "The AI Economic Shift"}})
    drive.tick()
    names = [c[2]["name"] for c in calls if c[1] == drive.UPLOAD]
    assert any("The AI Economic Shift" in n and n.endswith(".mp4") for n in names)
