"""Instagram Reels. Owner-approved posts only, mirroring the Facebook flow.

One Instagram professional account, set up once in the Meta app dashboard
("API setup with Unified login"). Meta gives that account a posting key that
does not expire, and the key and the account's number are kept in this site's
private settings. Posting reuses the same rendered vertical video and caption
already made for the other networks; nothing here generates or edits media.

Instagram does not take the video from this server directly. It fetches the
video from a web address instead, so each Reel gets a private, hard-to-guess
address that only works while that Reel is being sent.
"""
import logging
import os
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path

import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from backend import ad_results, campaign_api
from backend.photo_video_api import video_guard

router = APIRouter(prefix="/api/v1/instagram")
stop = threading.Event()
worker = None
log = logging.getLogger(__name__)

# Unified login keys work on Facebook's address, not graph.instagram.com.
API = "https://graph.facebook.com/v26.0/"
MISSING = "Instagram publishing needs a connected account."
CAPTION_LIMIT = 2200
names = {}


def owner(request: Request):
    video_guard(request)
    if request.method == "POST" and request.headers.get("origin") != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "Open Instagram posting in Owner Studio.")


def database():
    db = sqlite3.connect(campaign_api.root() / "instagram.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS reels(
        source TEXT, identifier TEXT, due REAL, state TEXT, title TEXT, description TEXT,
        video_path TEXT, media_id TEXT DEFAULT '', link TEXT DEFAULT '', token TEXT DEFAULT '',
        PRIMARY KEY(source,identifier))""")
    return db


def public_url():
    """This site's public address, which Instagram uses to fetch the video."""
    return (os.getenv("TRAFFICLIFT_PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")


def account():
    """The Instagram account to post to and its posting key, or None when not set up."""
    token = os.getenv("INSTAGRAM_ACCESS_TOKEN", "").strip()
    number = os.getenv("INSTAGRAM_ACCOUNT_ID", "").strip()
    if not token or not number.isdigit() or not public_url():
        return None
    return {"id": number, "access_token": token}


def username():
    """The connected account's name, asked for once. Empty when it cannot be read."""
    grant = account()
    if not grant:
        return ""
    if grant["id"] not in names:
        try:
            names[grant["id"]] = api("GET", grant["id"], params={"fields": "username"}).get("username", "")
        except (requests.RequestException, HTTPException, ValueError):
            return ""
    return names[grant["id"]]


def api(method, path, **kwargs):
    grant = account()
    if not grant:
        raise HTTPException(503, MISSING)
    params = kwargs.pop("params", {})
    params["access_token"] = grant["access_token"]
    response = requests.request(method, API + path, params=params, timeout=30,
                                allow_redirects=False, **kwargs)
    if response.status_code >= 400:
        # The reply names what Instagram objected to. It does not contain the key.
        log.warning("Instagram refused %s %s: %s %s", method, path.split("/")[-1],
                    response.status_code, response.text[:600])
    response.raise_for_status()
    return response.json()


@router.get("/status", dependencies=[Depends(owner)])
def status():
    grant = account()
    return {"configured": bool(grant), "connected": bool(grant), "username": username() or None}


@router.get("/media/{token}.mp4", include_in_schema=False)
def media(token: str):
    """The video for one Reel, for Instagram to fetch. Works only while that Reel is being sent."""
    if not 20 <= len(token) <= 128:
        raise HTTPException(404)
    with closing(database()) as db:
        row = db.execute("SELECT video_path FROM reels WHERE token=? AND state='uploading'", (token,)).fetchone()
    if not row or not Path(row["video_path"]).is_file():
        raise HTTPException(404)
    return FileResponse(row["video_path"], media_type="video/mp4",
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


@router.post("/campaign/{job}", dependencies=[Depends(owner)])
def post_campaign(job: uuid.UUID):
    """Send one finished, editor-checked campaign video to Instagram as a Reel, once."""
    import json
    import zipfile
    from backend.campaign_editor import verified
    if not account():
        raise HTTPException(409, "Connect your Instagram account first. Nothing was posted.")
    folder = campaign_api.root() / job.hex
    with closing(campaign_api.database()) as db:
        row = db.execute("SELECT product FROM jobs WHERE id=? AND status='ready'", (job.hex,)).fetchone()
        saved = db.execute("SELECT data FROM products WHERE id=?", (row["product"],)).fetchone() if row else None
    if not row or not verified(folder, "video") or not verified(folder, "kit"):
        raise HTTPException(409, "This campaign needs a verified video. Create a new campaign.")
    with zipfile.ZipFile(folder / "campaign.zip") as archive:
        caption = archive.read("instagram-reels.txt").decode()
    title = json.loads(saved["data"])["name"] if saved else campaign_api.HOLIDAY["name"]
    # Instagram captions cannot hold a tappable link and the profile has no link button, so the caption
    # names the website address instead (the same rule as TikTok).
    from backend.buffer_publisher import tiktok_caption
    caption = tiktok_caption(caption, title)
    queue("campaign", job.hex, title, caption, folder / "video.mp4", when=time.time() + 60)
    return {"state": status_for("campaign", job.hex)}


def queue(source, identifier, title, description, video_path, when=None):
    """Schedule one Reel. Re-queuing a failed post from the same source tries again."""
    with closing(database()) as db, db:
        db.execute("""INSERT INTO reels(source,identifier,due,state,title,description,video_path)
                      VALUES(?,?,?,'scheduled',?,?,?)
                      ON CONFLICT(source,identifier) DO UPDATE SET due=excluded.due, title=excluded.title,
                      description=excluded.description, video_path=excluded.video_path,
                      state=CASE WHEN reels.state='failed' THEN 'scheduled' ELSE reels.state END""",
                   (source, identifier, when or time.time(), title, description, str(video_path)))


def status_for(source, identifier):
    with closing(database()) as db:
        row = db.execute("SELECT state FROM reels WHERE source=? AND identifier=?", (source, identifier)).fetchone()
    return row["state"] if row else None


def change(row, state, media_id="", link=""):
    with closing(database()) as db, db:
        db.execute("UPDATE reels SET state=?,media_id=?,link=? WHERE source=? AND identifier=?",
                   (state, media_id, link, row["source"], row["identifier"]))


def publish(row):
    from backend import post_safety
    grant = account()
    with closing(database()) as db:
        history = [(r['video_path'], 'instagram:' + r['source'] + ':' + r['identifier'])
                   for r in db.execute("SELECT * FROM reels WHERE state NOT IN ('scheduled','uploading')")
                   if (r['source'], r['identifier']) != (row['source'], row['identifier'])]
    return post_safety.send('instagram', (grant or {}).get('id'), row['video_path'],
                            'instagram:' + row['source'] + ':' + row['identifier'],
                            lambda: _publish_once(row), history)


def _publish_once(row):
    media_file = Path(row["video_path"])
    if not media_file.is_file():
        raise ValueError("Media changed")
    grant = account()
    base = public_url()
    if not grant or not base:
        raise ValueError("No connected account")
    container = api("POST", grant["id"] + "/media", params={
        "media_type": "REELS", "video_url": base + "/api/v1/instagram/media/" + row["token"] + ".mp4",
        "caption": row["description"][:CAPTION_LIMIT], "share_to_feed": "true"})["id"]
    # Instagram fetches and checks the video on its side. This usually takes under a minute.
    for _ in range(30):
        state = api("GET", container, params={"fields": "status_code"}).get("status_code")
        if state == "FINISHED":
            break
        if state in ("ERROR", "EXPIRED"):
            raise ValueError("Video failed")
        time.sleep(10)
    else:
        raise ValueError("Video not ready")
    # From here the Reel may be public even if the confirmation is lost.
    change(row, "submitting")
    media_id = api("POST", grant["id"] + "/media_publish", params={"creation_id": container})["id"]
    link = ""
    try:
        link = api("GET", media_id, params={"fields": "permalink"}).get("permalink", "")
    except requests.RequestException:
        pass
    change(row, "published", media_id, link or "https://www.instagram.com/" + username())


def tick():
    with closing(database()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM reels WHERE state='scheduled' AND due<=? ORDER BY due LIMIT 1",
                         (time.time(),)).fetchone()
        if row:
            token = secrets.token_urlsafe(32)
            db.execute("UPDATE reels SET state='uploading',token=? WHERE source=? AND identifier=?",
                      (token, row["source"], row["identifier"]))
            row = {**dict(row), "token": token}
    if row:
        try:
            publish(row)
        except Exception as problem:
            log.warning("Instagram Reel was not confirmed: %s", type(problem).__name__)
            with closing(database()) as db, db:
                db.execute("""UPDATE reels SET state=CASE WHEN state='submitting' THEN 'check profile' ELSE 'failed' END
                              WHERE source=? AND identifier=? AND state!='published'""",
                          (row["source"], row["identifier"]))
        finally:
            # The video address stops working as soon as this Reel is done, whatever happened.
            with closing(database()) as db, db:
                db.execute("UPDATE reels SET token='' WHERE source=? AND identifier=?",
                           (row["source"], row["identifier"]))
    with closing(database()) as db, db:
        for item in db.execute("SELECT * FROM reels WHERE state='published'").fetchall():
            with closing(ad_results.database()) as analytics, analytics:
                ad_results.add_subject(analytics, ad_results.Subject(
                    platform="Instagram", scope="Post", label=item["title"], reference=item["link"]))
            db.execute("UPDATE reels SET state='published and tracked' WHERE source=? AND identifier=?",
                      (item["source"], item["identifier"]))


def run():
    while not stop.wait(10):
        try:
            tick()
        except Exception:
            continue


@router.on_event("startup")
def start():
    global worker
    if account() and (not worker or not worker.is_alive()):
        with closing(database()) as db, db:
            db.execute("UPDATE reels SET state='scheduled',token='' WHERE state='uploading'")
            db.execute("UPDATE reels SET state='check profile',token='' WHERE state='submitting'")
        stop.clear()
        worker = threading.Thread(target=run, daemon=True)
        worker.start()


@router.on_event("shutdown")
def shutdown():
    stop.set()
