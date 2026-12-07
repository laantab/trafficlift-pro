"""Instagram Reels. Owner-approved posts only, mirroring the Facebook flow.

One Instagram professional account, connected once with Instagram's own login
(no Facebook Page needed). Posting reuses the same rendered vertical video and
caption already made for the other networks; nothing here generates or edits media.

Instagram does not accept an upload from this server. It fetches the video from
a web address instead, so each Reel gets a private, hard-to-guess address that
only works while that Reel is being sent.
"""
import hashlib
import logging
import os
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode

import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse

from backend import ad_results, campaign_api
from backend import publishing_store as store
from backend.photo_video_api import video_guard

router = APIRouter(prefix="/api/v1/instagram")
stop = threading.Event()
worker = None
log = logging.getLogger(__name__)

API = "https://graph.instagram.com/v25.0/"
AUTH_URL = "https://www.instagram.com/oauth/authorize"
CODE_URL = "https://api.instagram.com/oauth/access_token"
LONG_URL = "https://graph.instagram.com/access_token"
REFRESH_URL = "https://graph.instagram.com/refresh_access_token"
COOKIE = "trafficlift_instagram_oauth"
CALLBACK = "/api/v1/instagram/callback"
# The first lets TrafficLift read the account's name; the second lets it publish Reels.
SCOPES = ("instagram_business_basic", "instagram_business_content_publish")
MISSING = "Instagram publishing needs a connected account."
CAPTION_LIMIT = 2200
# A long-lived token lasts 60 days. Renew it once it has under 20 days left.
RENEW_BEFORE = 20 * 86400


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


def app_keys():
    """Instagram app ID and secret, kept in the deployment's private settings."""
    app_id, secret = os.getenv("INSTAGRAM_APP_ID", ""), os.getenv("INSTAGRAM_APP_SECRET", "")
    return (app_id, secret) if app_id and secret else None


def public_url():
    """This site's public address, which Instagram uses to fetch the video."""
    return (os.getenv("TRAFFICLIFT_PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")


def configured():
    return bool(app_keys()) and bool(os.getenv("TRAFFICLIFT_PUBLISHING_KEY")) and bool(public_url())


def account():
    """The connected Instagram account: id, username, access token and its expiry."""
    return store.get("instagram", "owner")


def fresh_account():
    """The connected account, with its token renewed when it is getting old."""
    grant = account()
    if not grant or grant.get("expires_at", 0) - time.time() > RENEW_BEFORE:
        return grant
    try:
        response = requests.get(REFRESH_URL, params={"grant_type": "ig_refresh_token",
                                "access_token": grant["access_token"]}, timeout=30, allow_redirects=False)
        response.raise_for_status()
        renewed = response.json()
        grant = {**grant, "access_token": renewed["access_token"],
                 "expires_at": time.time() + int(renewed.get("expires_in", 60 * 86400))}
        store.put("instagram", "owner", grant)
    except (requests.RequestException, KeyError, ValueError):
        # The current token may still work. If it does not, the post fails and says so.
        log.warning("Instagram token could not be renewed.")
    return grant


def api(method, path, **kwargs):
    grant = fresh_account()
    if not grant:
        raise HTTPException(503, MISSING)
    params = kwargs.pop("params", {})
    params["access_token"] = grant["access_token"]
    response = requests.request(method, API + path, params=params, timeout=30,
                                allow_redirects=False, **kwargs)
    if response.status_code >= 400:
        log.warning("Instagram refused %s %s: %s %s", method, path.split("/")[-1],
                    response.status_code, response.text[:600])
    response.raise_for_status()
    return response.json()


@router.get("/status", dependencies=[Depends(owner)])
def status():
    grant = account()
    return {"configured": configured(), "connected": bool(grant),
            "username": grant.get("username") if grant else None}


@router.get("/connect", dependencies=[Depends(owner)])
def connect(request: Request):
    """Send the signed-in owner to Instagram's own permission screen."""
    keys = app_keys()
    if not keys:
        raise HTTPException(503, "Instagram connection is awaiting server setup.")
    state, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    store.put("instagram", "pending", {"state": hashlib.sha256(state.encode()).hexdigest(),
              "browser": hashlib.sha256(browser.encode()).hexdigest(), "expires_at": time.time() + 600})
    url = AUTH_URL + "?" + urlencode({
        "client_id": keys[0], "redirect_uri": str(request.base_url).rstrip("/") + CALLBACK,
        "response_type": "code", "scope": ",".join(SCOPES), "state": state})
    response = RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})
    response.set_cookie(COOKIE, browser, httponly=True, secure=True, samesite="lax", max_age=600, path=CALLBACK)
    return response


@router.get("/callback")
def callback(request: Request, state: str = "", code: str = "", error: str = ""):
    # Keep the one-time code out of the access log.
    request.scope["query_string"] = b""
    request.scope["raw_path"] = request.url.path.encode()
    keys = app_keys()
    if not keys:
        raise HTTPException(503, "Instagram connection is awaiting server setup.")
    pending = store.pop("instagram", "pending")
    browser = request.cookies.get(COOKIE, "")
    # Instagram may add "#_" to the end of what it sends back.
    state, code = state.removesuffix("#_"), code.removesuffix("#_")
    if (not pending or not state or len(state) > 128 or not browser or pending["expires_at"] < time.time()
            or not secrets.compare_digest(pending["state"], hashlib.sha256(state.encode()).hexdigest())
            or not secrets.compare_digest(pending["browser"], hashlib.sha256(browser.encode()).hexdigest())):
        raise HTTPException(400, "Instagram connection request expired. Connect again from Owner Studio.")
    if error or not code or len(code) > 4096:
        raise HTTPException(400, "Instagram connection was declined. Connect again when ready.")
    redirect_uri = str(request.base_url).rstrip("/") + CALLBACK
    try:
        short = requests.post(CODE_URL, data={
            "client_id": keys[0], "client_secret": keys[1], "grant_type": "authorization_code",
            "redirect_uri": redirect_uri, "code": code}, timeout=30, allow_redirects=False)
        short.raise_for_status()
        answer = short.json()
        # Instagram has returned this both bare and wrapped in a one-item "data" list.
        answer = (answer.get("data") or [answer])[0]
        long = requests.get(LONG_URL, params={
            "grant_type": "ig_exchange_token", "client_secret": keys[1],
            "access_token": answer["access_token"]}, timeout=30, allow_redirects=False)
        long.raise_for_status()
        token = long.json()
        me = requests.get(API + "me", params={"fields": "user_id,username",
                          "access_token": token["access_token"]}, timeout=30, allow_redirects=False)
        me.raise_for_status()
        profile = me.json()
        grant = {"id": str(profile["user_id"]), "username": profile.get("username", ""),
                 "access_token": token["access_token"],
                 "expires_at": time.time() + int(token.get("expires_in", 60 * 86400))}
    except (requests.RequestException, KeyError, ValueError, IndexError, TypeError):
        raise HTTPException(502, "Instagram did not complete the connection. Connect again.")
    store.put("instagram", "owner", grant)
    start()
    response = RedirectResponse("/owner?instagram=connected", status_code=303,
                                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    response.delete_cookie(COOKIE, path=CALLBACK)
    return response


@router.post("/disconnect", dependencies=[Depends(owner)])
def disconnect():
    store.pop("instagram", "owner")
    return {"connected": False}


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
    queue("campaign", job.hex, title, caption, folder / "video.mp4", when=time.time() + 60)
    return {"state": status_for("campaign", job.hex)}


def queue(source, identifier, title, description, video_path, when=None):
    """Schedule one Reel. Re-queuing a failed post from the same source tries again."""
    with closing(database()) as db, db:
        db.execute("""INSERT INTO reels(source,identifier,due,state,title,description,video_path)
                      VALUES(?,?,?,'scheduled',?,?,?)
                      ON CONFLICT(source,identifier) DO UPDATE SET due=excluded.due, title=excluded.title,
                      description=excluded.description, video_path=excluded.video_path,
                      state=CASE WHEN reels.state IN ('failed','check profile') THEN 'scheduled' ELSE reels.state END""",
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
    media_file = Path(row["video_path"])
    if not media_file.is_file():
        raise ValueError("Media changed")
    grant = fresh_account()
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
    change(row, "published", media_id, link or "https://www.instagram.com/" + grant.get("username", ""))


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
    if app_keys() and (not worker or not worker.is_alive()):
        with closing(database()) as db, db:
            db.execute("UPDATE reels SET state='scheduled',token='' WHERE state='uploading'")
            db.execute("UPDATE reels SET state='check profile',token='' WHERE state='submitting'")
        stop.clear()
        worker = threading.Thread(target=run, daemon=True)
        worker.start()


@router.on_event("shutdown")
def shutdown():
    stop.set()
