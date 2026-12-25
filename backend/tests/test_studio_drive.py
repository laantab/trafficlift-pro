"""The private studio can only add backups to its own Drive folder. No network."""
import json
import time

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend import drive_backup as drive, publishing_store as store, studio_drive as sd

HOME = "https://studio.example"
STATE = "s" * 30
KEY = "k" * 43


class Reply:
    def __init__(self, status=200, body=None, location=""):
        self.status_code, self._body, self.headers = status, body or {}, {"Location": location}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(sd, "STUDIO", sd.digest(HOME))
    owner = {"in": True}

    def guard(request):
        if not owner["in"]:
            raise HTTPException(401)
    monkeypatch.setattr(sd, "video_guard", guard)
    store.put("drive", "owner", {"access_token": "a", "refresh_token": "r", "expires_at": time.time() + 3600,
                                 "connected_at": 0, "folder_id": "videos", "problem": ""})
    calls = []

    def google(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if url.endswith("/mine"):
            return Reply(200, {"id": "mine", "parents": ["studio"]})
        if url.endswith("/other"):
            return Reply(200, {"id": "other", "parents": ["videos"]})
        if url.startswith(drive.UPLOAD):
            return Reply(200, location="https://www.googleapis.com/upload/drive/v3/files?upload_id=1")
        return Reply(200, {"id": "studio", "trashed": False})
    monkeypatch.setattr(drive.youtube, "call", google)
    app = FastAPI()
    app.include_router(sd.router)
    client = TestClient(app, follow_redirects=False)
    client.owner, client.calls = owner, calls
    return client


def code(web):
    sent = web.get("/api/v1/studio-drive/link", params={"back": HOME, "state": STATE})
    assert sent.status_code == 303 and sent.headers["location"].startswith(HOME + "/drive/linked?")
    return sent.headers["location"].split("code=")[1].split("&")[0]


def link(web):
    return web.post("/api/v1/studio-drive/claim", json={"code": code(web), "key_hash": sd.digest(KEY)})


def save(web, key=KEY, home=HOME, **more):
    return web.post("/api/v1/studio-drive/file", json={"name": "Ad - Stick.mp4", "mime": "video/mp4", "size": 9, **more},
                    headers={"Authorization": "Bearer " + key, "X-Studio-Origin": home})


def test_only_the_owner_can_link_and_only_to_the_studio(web):
    assert web.get("/api/v1/studio-drive/link", params={"back": "https://evil.example", "state": STATE}).status_code == 400
    web.owner["in"] = False
    first = web.get("/api/v1/studio-drive/link", params={"back": HOME, "state": STATE})
    assert first.status_code == 401 and "Yes, connect it" in first.text and "again=1" in first.text
    second = web.get("/api/v1/studio-drive/link", params={"back": HOME, "state": STATE, "again": 1})
    assert second.status_code == 401 and "sign in first" in second.text
    assert store.get("studio_code", "owner") is None


def test_a_code_works_once_and_a_wrong_guess_spends_it(web):
    good = code(web)
    body = {"key_hash": sd.digest(KEY)}
    assert web.post("/api/v1/studio-drive/claim", json={**body, "code": "x" * 43}).status_code == 403
    assert web.post("/api/v1/studio-drive/claim", json={**body, "code": good}).status_code == 403
    good = code(web)
    assert web.post("/api/v1/studio-drive/claim", json={**body, "code": good}).status_code == 200
    assert web.post("/api/v1/studio-drive/claim", json={**body, "code": good}).status_code == 403


def test_nothing_is_saved_without_the_key(web):
    assert save(web).status_code == 401
    link(web)
    assert save(web, key="wrong").status_code == 401
    assert save(web, home="https://evil.example").status_code == 400
    assert save(web, mime="text/html").status_code == 422
    assert web.calls == []


def test_a_file_goes_into_the_studio_folder(web):
    link(web)
    answer = save(web)
    assert answer.status_code == 200 and answer.json()["upload"].startswith("https://www.googleapis.com/")
    method, url, sent = web.calls[-1]
    assert (method, url) == ("POST", drive.UPLOAD)
    assert sent["json"] == {"name": "Ad - Stick.mp4", "parents": ["studio"]} and sent["headers"]["Origin"] == HOME
    assert store.get("drive", "owner")["folder_id"] == "videos"          # TrafficLift's own folder is untouched
    assert web.get("/api/v1/studio-drive/status", headers={"Authorization": "Bearer " + KEY}).json()["folder"].endswith("/studio")


def test_only_the_studios_own_files_can_be_replaced(web):
    link(web)
    save(web, replace="mine")
    assert web.calls[-1][:2] == ("PATCH", drive.UPLOAD + "/mine")
    save(web, replace="other")
    assert web.calls[-1][:2] == ("POST", drive.UPLOAD)


def test_there_is_a_daily_limit(web, monkeypatch):
    link(web)
    monkeypatch.setattr(sd, "A_DAY", 1)
    assert save(web).status_code == 200
    assert save(web).status_code == 429
