"""A video is erased only when Drive has the same bytes and posting is finished. No network."""
import hashlib
import json
import os
import time
import zipfile
from contextlib import closing

import pytest
from cryptography.fernet import Fernet

from backend import (autopilot, buffer_publisher, campaign_api, drive_backup as drive, drive_offload as offload,
                     growth_api, instagram_publisher, publishing_store as store)

VIDEO = b"finished video"
JOB = "a" * 32


class Reply:
    status_code, text = 200, ""

    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    offload._checked.clear()
    store.put("drive", "owner", {"access_token": "a", "refresh_token": "r", "expires_at": time.time() + 9000,
                                 "connected_at": 0, "folder_id": "f", "problem": ""})
    answer = {"id": "d1", "size": str(len(VIDEO)), "md5Checksum": hashlib.md5(VIDEO).hexdigest(), "trashed": False}
    monkeypatch.setattr(drive.youtube, "call", lambda *a, **k: Reply(answer))
    with campaign_api.database() as db:
        db.execute("INSERT INTO jobs VALUES(?,'maya',0,'ready')", (JOB,))
    folder = campaign_api.root() / JOB
    folder.mkdir()
    (folder / "video.mp4").write_bytes(VIDEO)
    (folder / "editorial.json").write_text("{}")
    with zipfile.ZipFile(folder / "campaign.zip", "w") as kit:
        kit.writestr("video.mp4", VIDEO)
        kit.writestr("tiktok.txt", "A caption")
    age(folder / "video.mp4", 2)
    copied("campaign", JOB)
    posted("published")
    return answer


def age(path, days):
    os.utime(path, (time.time() - days * 86400,) * 2)


def copied(source, identifier, file_id="d1"):
    with closing(drive.database()) as db, db:
        db.execute("INSERT OR REPLACE INTO copies(source,identifier,name,state,file_id,at) VALUES(?,?,?,'saved',?,0)",
                   (source, identifier, "n", file_id))


def posted(state, source="campaign", identifier=JOB, channel="c"):
    with closing(buffer_publisher.database()) as db, db:
        db.execute("INSERT OR REPLACE INTO posts(source,identifier,channel,state) VALUES(?,?,?,?)",
                   (source, identifier, channel, state))


def here():
    return (campaign_api.root() / JOB / "video.mp4").is_file()


def test_posted_and_copied_video_is_erased_but_its_records_stay(site):
    assert offload.tick() == 1 and not here()
    folder = campaign_api.root() / JOB
    with zipfile.ZipFile(folder / "campaign.zip") as kit:
        assert kit.namelist() == ["tiktok.txt"]
    assert (folder / "editorial.json").is_file()
    assert offload.drive_link(folder) == "https://drive.google.com/file/d/d1/view"
    assert offload.tick() == 0


@pytest.mark.parametrize("change", [{"trashed": True}, {"size": "3"}, {"md5Checksum": "x"}, {"md5Checksum": None},
                                    {"trashed": None}])
def test_kept_when_the_drive_copy_is_not_exact(site, change):
    site.update(change)
    assert offload.tick() == 0 and here()


@pytest.mark.parametrize("state", ["scheduled", "sending", "something new"])
def test_kept_while_any_network_is_waiting(site, state):
    posted(state, channel="other")
    assert offload.tick() == 0 and here()


def test_kept_when_never_posted_or_never_copied(site):
    with closing(buffer_publisher.database()) as db, db:
        db.execute("DELETE FROM posts")
    assert offload.tick() == 0 and here()
    posted("published")
    with closing(drive.database()) as db, db:
        db.execute("DELETE FROM copies")
    assert offload.tick() == 0 and here()


def test_failed_post_keeps_the_video_a_week_and_new_ones_a_day(site):
    video = campaign_api.root() / JOB / "video.mp4"
    age(video, .5)
    assert offload.tick() == 0
    with closing(instagram_publisher.database()) as db, db:
        db.execute("INSERT INTO reels(source,identifier,state) VALUES('campaign',?,'failed')", (JOB,))
    age(video, 2)
    assert offload.tick() == 0 and here()
    age(video, 8)
    assert offload.tick() == 1


def test_video_autopilot_is_sending_is_kept(site):
    with closing(autopilot.database()) as db, db:
        columns = [r[1] for r in db.execute("PRAGMA table_info(plans)")]
        values = {"product": "maya", "job": JOB}
        db.execute("INSERT INTO plans(%s) VALUES(%s)" % (",".join(columns), ",".join("?" * len(columns))),
                   [values.get(c, "0") for c in columns])
    assert offload.tick() == 0 and here()


def upload(source, state="published", **job):
    media = campaign_api.studio.storage() / "publishing" / "media"
    media.mkdir(parents=True, exist_ok=True)
    (media / "h1.mp4").write_bytes(VIDEO)
    age(media / "h1.mp4", 2)
    store.put("media", "m1", {"id": "m1", "media_hash": "h1", "product": {"title": "x"}})
    store.create_job({"id": "y1", "state": state, "snapshot": {"source": source, "campaign_id": "", "media_hash": "h1"},
                      **job}, "y1")
    copied("upload", "m1")
    return media / "h1.mp4"


def test_youtube_copy_is_erased_after_upload_only(site):
    video = upload("growth", state="queued")
    offload.tick()
    assert video.is_file()
    offload._checked.clear()
    value = store.job("y1")
    value.update(state="public", video_id="abcdefghijk")
    store.save_job(value)
    offload.tick()
    assert not video.is_file()


def test_owner_upload_is_kept_a_week_and_a_commercial_always(site):
    video = upload("", state="public", video_id="abcdefghijk")
    offload.tick()
    assert video.is_file()
    with closing(autopilot.database()) as db, db:
        db.execute("INSERT INTO commercials(product,media,title,captions,synthetic,every) VALUES('maya','m1','t','[]',0,3)")
    age(video, 30)
    offload.tick()
    assert video.is_file()
    with closing(autopilot.database()) as db, db:
        db.execute("DELETE FROM commercials")
    offload.tick()
    assert not video.is_file()


def test_unposted_tip_waiting_for_the_owner_is_kept(site):
    with closing(growth_api.database()) as db, db:
        db.execute("INSERT INTO videos VALUES(?,NULL,'ready','[]','')", ("b" * 32,))
    folder = growth_api.root() / ("b" * 32)
    folder.mkdir()
    (folder / "video.mp4").write_bytes(VIDEO)
    age(folder / "video.mp4", 40)
    copied("growth", "b" * 32)
    offload.tick()
    assert (folder / "video.mp4").is_file()


def test_not_connected_does_nothing(site):
    store.pop("drive", "owner")
    assert offload.tick() == 0 and here()


def test_two_records_of_one_file_do_not_stop_the_round(site):
    video = upload("growth", state="public", video_id="abcdefghijk")
    store.put("media", "m2", {"id": "m2", "media_hash": "h1", "product": {"title": "y"}})
    copied("upload", "m2")
    assert offload.tick() == 2 and not video.is_file() and not here()
