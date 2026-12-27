"""Erase a video from the site once Google Drive holds an exact copy and posting is finished.

Asked for by the owner on Dec 26 2026, because the site's storage is small. A video is erased only when
all of this is true, and is kept whenever anything is unclear:

* Google Drive itself reports the copy: not in the trash, same size, same MD5 as the file here.
* It has been posted at least once, and no network still has it waiting or part-sent.
* It is a day old. If a post failed, or the owner uploaded the video himself, it is a week old.
* It is not the video Autopilot is sending now, and not a commercial the owner keeps in rotation.

Captions, titles, checks and every record stay. ``drive.json`` beside them says where the video went.
"""
import hashlib
import json
import logging
import os
import sqlite3
import time
import zipfile
from contextlib import closing
from pathlib import Path

log = logging.getLogger(__name__)
DAY = 86400
WAIT, LONG_WAIT = DAY, 7 * DAY
DONE = {"published", "published and tracked"}
UNSURE = {"failed", "check feed", "check profile", "check board"}
MADE_HERE = {"owner-studio", "growth"}      # YouTube uploads TrafficLift queued from its own finished videos
RECHECK = 6 * 3600
_checked = {}


def drive_link(folder):
    """Where an erased video can be watched in Google Drive, or an empty string."""
    try:
        file_id = json.loads((Path(folder) / "drive.json").read_text(encoding="utf-8"))["file_id"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return "https://drive.google.com/file/d/%s/view" % file_id


def queues():
    """{(source, video id): [states]} across every network but YouTube."""
    from backend import buffer_publisher, facebook_publisher, instagram_publisher, pinterest_queue
    found = {}
    for module, query in (
            (buffer_publisher, "SELECT source,identifier,state FROM posts"),
            (facebook_publisher, "SELECT source,identifier,state FROM reels"),
            (instagram_publisher, "SELECT source,identifier,state FROM reels"),
            (pinterest_queue, "SELECT 'campaign',campaign,state FROM pins")):
        with closing(module.database()) as db:
            for source, identifier, state in db.execute(query):
                found.setdefault((source, identifier), []).append(state)
    return found


def youtube_jobs():
    """Every YouTube upload as (origin, video id, file hash, state). An accepted upload counts as published."""
    from backend import publishing_store as store
    with store.database() as db:
        rows = [row["payload"] for row in db.execute("SELECT payload FROM jobs")]
    found = []
    for job in map(store.unseal, rows):
        snapshot = job.get("snapshot") or {}
        state = "published" if job.get("video_id") else ("failed" if job.get("state") in ("failed", "needs_attention")
                                                         else "waiting")
        found.append((snapshot.get("source", ""), snapshot.get("campaign_id", ""), snapshot.get("media_hash", ""), state))
    return found


def wait_for(states, owners_own=False):
    """Seconds a video with these posting states must be kept, or None to keep it for now."""
    if not any(state in DONE for state in states):
        return None
    if any(state not in DONE and state not in UNSURE for state in states):
        return None
    return LONG_WAIT if owners_own or any(state in UNSURE for state in states) else WAIT


def candidates(now):
    """Videos whose posting is finished: (copy source, copy id, video path, folder or None)."""
    from backend import autopilot, campaign_api, growth_api
    from backend import publishing_store as store
    sent, uploads = queues(), youtube_jobs()
    with closing(autopilot.database()) as db:
        busy = {row[0] for row in db.execute("SELECT job FROM plans WHERE job!=''")}
        busy |= {row[0] for row in db.execute("SELECT job FROM commercials WHERE job!=''")}
        rotating = {row[0] for row in db.execute("SELECT media FROM commercials")}
    found = []
    for source, origin, module, table in (("campaign", "owner-studio", campaign_api, "jobs"),
                                          ("growth", "growth", growth_api, "videos")):
        with closing(module.database()) as db:
            ready = [row[0] for row in db.execute("SELECT id FROM %s WHERE status='ready'" % table)]
        for identifier in ready:
            states = sent.get((source, identifier), []) + [
                state for kind, video, _, state in uploads if kind == origin and video == identifier]
            wait = wait_for(states)
            folder = module.root() / identifier
            video = folder / "video.mp4"
            if wait and identifier not in busy and video.is_file() and now - video.stat().st_mtime > wait:
                found.append((source, identifier, video, folder))
    media = campaign_api.studio.storage() / "publishing" / "media"
    records = store.records("media")
    kept = {item.get("media_hash") for item in records if item.get("id") in rotating}
    for item in records:
        media_hash = str(item.get("media_hash", ""))
        video = media / (media_hash + ".mp4")
        if not media_hash or media_hash in kept or not video.is_file():
            continue
        jobs = [(kind, state) for kind, _, file_hash, state in uploads if file_hash == media_hash]
        wait = wait_for([state for _, state in jobs], owners_own=any(kind not in MADE_HERE for kind, _ in jobs))
        if wait and now - video.stat().st_mtime > wait:
            found.append(("upload", item["id"], video, None))
    return found


def same_in_drive(connection, file_id, video):
    """True only when Google Drive reports the very same bytes, outside the trash."""
    from backend import drive_backup as drive
    try:
        found = drive.check(drive.youtube.call("GET", drive.FILES + "/" + file_id, headers=drive.headers(connection),
                                               params={"fields": "id,size,md5Checksum,trashed"}), "check the copy")
    except FileNotFoundError:
        return False
    if found.get("trashed") is not False or str(found.get("size")) != str(video.stat().st_size):
        return False
    with video.open("rb") as stream:
        return hashlib.file_digest(stream, "md5").hexdigest() == found.get("md5Checksum")


def strip_kit(folder):
    """Take the second copy of the video out of a campaign's caption bundle. The captions stay."""
    kit = folder / "campaign.zip"
    if not kit.is_file():
        return
    smaller = folder / "campaign.small"
    try:
        with zipfile.ZipFile(kit) as old, zipfile.ZipFile(smaller, "w", zipfile.ZIP_DEFLATED) as new:
            for item in old.namelist():
                if not item.endswith(".mp4"):
                    new.writestr(item, old.read(item))
        os.replace(smaller, kit)
    finally:
        smaller.unlink(missing_ok=True)


def tick(now=None):
    """One round. Returns how many videos were erased."""
    from backend import drive_backup as drive
    now = now or time.time()
    connection = drive.credentials()
    if not connection:
        return 0
    with closing(drive.database()) as db:
        saved = {(row["source"], row["identifier"]): row["file_id"] for row in
                 db.execute("SELECT source,identifier,file_id FROM copies WHERE state='saved' AND file_id!=''")}
    erased = freed = 0
    for source, identifier, video, folder in candidates(now):
        key = (source, identifier)
        file_id = saved.get(key)
        if not file_id or now - _checked.get(key, 0) < RECHECK or not video.is_file():
            continue                    # two records can share one file: it may be gone already
        _checked[key] = now
        if not same_in_drive(connection, file_id, video):
            log.warning("Kept %s %s: its Google Drive copy could not be confirmed", source, identifier[:6])
            continue
        size = video.stat().st_size
        if folder:
            (folder / "drive.json").write_text(json.dumps({"file_id": file_id, "at": now}), encoding="utf-8")
        video.unlink()
        if folder:
            try:
                strip_kit(folder)
            except (OSError, zipfile.BadZipFile):
                log.warning("The caption bundle of %s was left as it was", identifier[:6])
        erased, freed = erased + 1, freed + size
    if erased:
        from backend import leftovers
        log.warning("OFFLOAD erased %d videos that are in Google Drive (%d MB); %d MB free",
                    erased, freed // (1024 * 1024), leftovers.free_mb())
    return erased


def safely():
    try:
        return tick()
    except (Exception, sqlite3.Error):
        log.exception("Videos already in Google Drive could not be checked")
        return 0
