"""Copy every finished TrafficLift video to the owner's Google Drive.

The owner connects Google Drive once from the Growth page. After that, each
video TrafficLift finishes (Autopilot and Launch Studio videos, and Photo
Video Studio videos, and videos the owner uploads himself) is uploaded to a "TrafficLift Videos" folder in Drive,
with its post captions beside it as a text file.

Only Google's narrow "drive.file" permission is asked for: TrafficLift can see
and change only the files and folder it makes, nothing else in the Drive.
Sign-in reuses the Google app and the callback address already set up for
YouTube, so no new Google settings are needed beyond turning on the Drive API.
Drive trouble never stops a video from posting anywhere else.
"""
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
import zipfile
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from backend import publishing_store as store
from backend import youtube_publisher as youtube
from backend.photo_video_api import storage, video_guard

router = APIRouter(prefix="/api/v1/drive")
log = logging.getLogger(__name__)
stop = threading.Event()
worker = None

SCOPE = "https://www.googleapis.com/auth/drive.file"
FILES = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER_NAME = "TrafficLift Videos"
FOLDER_TYPE = "application/vnd.google-apps.folder"
COOKIE = "trafficlift_youtube_oauth"  # Same callback address as YouTube, so the same cookie path.
MAX_TRIES = 3


def configured():
    return youtube.configured()


def parent_folder():
    """Optional Drive folder to put the "TrafficLift Videos" folder in (needs Drive access to it)."""
    return re.sub(r"[^A-Za-z0-9_-]", "", os.getenv("TRAFFICLIFT_DRIVE_PARENT_ID", ""))[:100]


def database():
    folder = storage() / "campaigns"
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "drive.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS copies(
        source TEXT, identifier TEXT, name TEXT, state TEXT, tries INTEGER DEFAULT 0,
        file_id TEXT DEFAULT '', problem TEXT DEFAULT '', at REAL,
        PRIMARY KEY(source, identifier))""")
    # The same bytes are kept in more than one place here; Drive needs them once.
    db.execute("CREATE TABLE IF NOT EXISTS files(sha TEXT PRIMARY KEY, file_id TEXT NOT NULL)")
    return db


# ---------- Google sign-in ----------

def guard(request, mutation=False):
    video_guard(request)
    if mutation and request.headers.get("origin", "").rstrip("/") != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "Open TrafficLift from its own website to change this.")
    if not configured():
        raise HTTPException(503, "Google sign-in is not set up on this site yet.")


@router.get("/status")
def status(request: Request):
    video_guard(request)
    ready = configured()
    connection = store.get("drive", "owner") if ready else None
    with closing(database()) as db:
        rows = [dict(r) for r in db.execute(
            "SELECT name, state, problem, at FROM copies ORDER BY at DESC LIMIT 10")]
    return JSONResponse({"configured": ready, "connected": bool(connection),
                         "folder_url": ("https://drive.google.com/drive/folders/" + connection["folder_id"])
                         if connection and connection.get("folder_id") else "",
                         "problem": connection.get("problem", "") if connection else "",
                         "recent": rows}, headers={"Cache-Control": "private, no-store"})


@router.post("/connect")
def connect(request: Request):
    guard(request, True)
    config = youtube.oauth_config()
    if str(request.base_url).rstrip("/") != config["redirect_uri"].split("/api/")[0]:
        raise HTTPException(503, "Open TrafficLift at its usual web address to connect Google Drive.")
    state, browser, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    state_hash = hashlib.sha256(state.encode()).hexdigest()
    store.put("oauth", state_hash, {"purpose": "drive", "verifier": verifier,
                                    "browser": hashlib.sha256(browser.encode()).hexdigest(),
                                    "expires_at": time.time() + 600})
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": config["client_id"], "redirect_uri": config["redirect_uri"],
        "response_type": "code", "scope": SCOPE, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256",
        "access_type": "offline", "prompt": "consent"})
    response = JSONResponse({"authorization_url": url}, headers={"Cache-Control": "no-store"})
    response.set_cookie(COOKIE, browser, httponly=True, secure=True, samesite="lax", max_age=600,
                        path="/api/v1/publishing/youtube/callback")
    return response


def finish(pending, code, error):
    """Called by the shared Google callback when the sign-in was for Drive."""
    if error or not code or len(code) > 4096:
        raise HTTPException(400, "Google Drive was not connected. Try again when ready.")
    config = youtube.oauth_config()
    tokens = youtube.data(youtube.call("POST", youtube.TOKEN, data={
        **config, "grant_type": "authorization_code", "code": code, "code_verifier": pending["verifier"]}))
    if SCOPE not in tokens.get("scope", "").split() or not tokens.get("refresh_token"):
        raise HTTPException(409, "Google did not give TrafficLift permission to save files. Connect again and allow it.")
    old = store.get("drive", "owner")
    if old:
        revoke(old["refresh_token"])
    store.put("drive", "owner", {"access_token": tokens["access_token"], "refresh_token": tokens["refresh_token"],
                                 "expires_at": time.time() + int(tokens.get("expires_in", 3600)),
                                 "connected_at": time.time(), "folder_id": "", "problem": "",
                                 "studio_folder": (old or {}).get("studio_folder", "")})
    response = RedirectResponse("/growth?drive=connected", status_code=303)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.delete_cookie(COOKIE, path="/api/v1/publishing/youtube/callback")
    return response


def revoke(token):
    try:
        youtube.call("POST", "https://oauth2.googleapis.com/revoke", data={"token": token})
    except HTTPException:
        pass


@router.post("/disconnect")
def disconnect(request: Request):
    guard(request, True)
    connection = store.pop("drive", "owner")
    if connection:
        revoke(connection["refresh_token"])
    return {"connected": False}


def credentials():
    connection = store.get("drive", "owner")
    if not connection:
        return None
    if connection["expires_at"] < time.time() + 90:
        result = youtube.call("POST", youtube.TOKEN, data={**youtube.oauth_config(), "grant_type": "refresh_token",
                                                          "refresh_token": connection["refresh_token"]})
        if result.status_code != 200 or not result.json().get("access_token"):
            note("Google Drive needs to be connected again.")
            return None
        body = result.json()
        connection.update(access_token=body["access_token"],
                          expires_at=time.time() + int(body.get("expires_in", 3600)))
        current = store.get("drive", "owner")
        if not current or current["refresh_token"] != connection["refresh_token"]:
            return None  # Disconnected or reconnected meanwhile.
        current.update(access_token=connection["access_token"], expires_at=connection["expires_at"])
        store.put("drive", "owner", current)
        connection = current
    return connection


def note(problem="", **fields):
    current = store.get("drive", "owner")
    if current:
        current.update(problem=problem, **fields)
        store.put("drive", "owner", current)


# ---------- Uploading ----------

class DriveProblem(Exception):
    pass


def headers(connection):
    return {"Authorization": "Bearer " + connection["access_token"]}


def check(response, what):
    if response.status_code in (200, 201):
        return response.json()
    if response.status_code in (401, 403):
        body = response.text[:600]
        if "accessNotConfigured" in body or "has not been used in project" in body:
            raise DriveProblem("The Google Drive API is turned off for TrafficLift's Google app.")
        raise DriveProblem("Google Drive refused " + what + ". Connect Google Drive again.")
    if response.status_code == 404:
        raise FileNotFoundError(what)
    raise DriveProblem("Google Drive could not " + what + " right now.")


def folder(connection):
    """The "TrafficLift Videos" folder, made once and remembered."""
    if connection.get("folder_id"):
        try:
            found = check(youtube.call("GET", FILES + "/" + connection["folder_id"], headers=headers(connection),
                                       params={"fields": "id,trashed"}), "find the videos folder")
            if not found.get("trashed"):
                return connection["folder_id"]
        except FileNotFoundError:
            pass
    meta = {"name": FOLDER_NAME, "mimeType": FOLDER_TYPE}
    made = None
    if parent_folder():
        try:
            made = check(youtube.call("POST", FILES, headers=headers(connection), params={"fields": "id"},
                                      json={**meta, "parents": [parent_folder()]}), "make the videos folder")
        except FileNotFoundError:
            made = None  # No access to that folder; make it at the top of My Drive instead.
    if not made:
        made = check(youtube.call("POST", FILES, headers=headers(connection), params={"fields": "id"}, json=meta),
                     "make the videos folder")
    connection["folder_id"] = made["id"]
    note(folder_id=made["id"])
    return made["id"]


def upload(connection, parent, name, path=None, text=None, mime="video/mp4"):
    meta = {"name": name, "parents": [parent]}
    if text is not None:
        data = text.encode("utf-8")
        mime = "text/plain"
    start = youtube.call("POST", UPLOAD, params={"uploadType": "resumable", "fields": "id"},
                         headers={**headers(connection), "Content-Type": "application/json; charset=UTF-8",
                                  "X-Upload-Content-Type": mime},
                         json=meta)
    if start.status_code != 200:
        check(start, "start the upload")
    session = start.headers.get("Location", "")
    parsed = urlsplit(session)
    if parsed.scheme != "https" or parsed.hostname != "www.googleapis.com":
        raise DriveProblem("Google Drive gave an unexpected upload address.")
    if text is not None:
        done = youtube.call("PUT", session, data=data, headers={"Content-Type": mime})
    else:
        with open(path, "rb") as handle:
            done = youtube.call("PUT", session, data=handle, headers={
                "Content-Type": mime, "Content-Length": str(Path(path).stat().st_size)})
    return check(done, "save " + name)["id"]


def safe_name(value):
    value = re.sub(r"[^\w .,'()&-]+", "", str(value or "Video"), flags=re.UNICODE).strip()
    return re.sub(r"\s+", " ", value)[:80] or "Video"


def safe_file(value):
    """A file name with its ending kept, using only plain characters."""
    stem, dot, ending = str(value).rpartition(".")
    return re.sub(r"[^\w .-]+", "", stem if dot else ending, flags=re.UNICODE).strip()[:120] + (
        "." + re.sub(r"[^a-z0-9]", "", ending.lower())[:5] if dot else "")


def captions(archive_path):
    """All post texts from a campaign's caption bundle, one section per network."""
    try:
        with zipfile.ZipFile(archive_path) as archive:
            parts = []
            for item in sorted(archive.namelist()):
                if item.endswith(".txt"):
                    label = Path(item).stem.replace("-", " ").title()
                    parts.append(label + "\n" + archive.read(item).decode("utf-8", "replace").strip())
            return "\n\n".join(parts)
    except (OSError, zipfile.BadZipFile):
        return ""


def finished_videos(since=0):
    """Every finished video made after `since`: (source, id, title, video path, captions text)."""
    found = []
    from backend import campaign_api
    names = {}
    try:
        with closing(campaign_api.database()) as db:
            for row in db.execute("SELECT * FROM products"):
                names[row["id"]] = json.loads(row["data"]).get("name", "")
            jobs = [dict(r) for r in db.execute("SELECT id, product FROM jobs WHERE status='ready'")]
    except sqlite3.Error:
        jobs = []
    names.setdefault("holiday", getattr(campaign_api, "HOLIDAY", {}).get("name", "Holiday"))
    for job in jobs:
        video = campaign_api.root() / job["id"] / "video.mp4"
        if video.is_file() and video.stat().st_mtime >= since:
            found.append(("campaign", job["id"], names.get(job["product"]) or job["product"], video,
                          lambda j=job["id"]: captions(campaign_api.root() / j / "campaign.zip")))
    # Tip videos and one-off stock videos.
    from backend import growth_api, growth_plan
    try:
        with closing(growth_api.database()) as db:
            tips = [dict(r) for r in db.execute("SELECT id, day FROM videos WHERE status='ready'")]
    except sqlite3.Error:
        tips = []
    for tip in tips:
        video = growth_api.root() / tip["id"] / "video.mp4"
        if video.is_file() and video.stat().st_mtime >= since:
            try:
                title = growth_plan.entry(tip["day"])["topic"] if tip["day"] is not None else "Tip video"
            except Exception:
                title = "Tip video"
            found.append(("growth", tip["id"], title, video, lambda: ""))
    # Videos the owner uploaded himself (Launch Studio "use my own video"), such as book videos.
    media = storage() / "publishing" / "media"
    try:
        uploads = store.records("media")
    except HTTPException:
        uploads = []
    for item in uploads:
        video = media / (str(item.get("media_hash", "")) + ".mp4")
        if item.get("id") and video.is_file() and video.stat().st_mtime >= since:
            found.append(("upload", item["id"], (item.get("product") or {}).get("title") or "My video", video,
                          lambda: ""))
    root = storage()
    if root.is_dir():
        for record_path in root.glob("*/job.json"):
            try:
                record = json.loads(record_path.read_text())
            except (OSError, ValueError):
                continue
            video = record_path.parent / "video.mp4"
            if record.get("status") == "succeeded" and video.is_file() and video.stat().st_mtime >= since:
                found.append(("photo", record_path.parent.name, record.get("name") or "Product video", video,
                              lambda: ""))
    return found


def tick():
    connection = credentials()
    if not connection:
        return
    with closing(database()) as db:
        done = {(r["source"], r["identifier"]): dict(r) for r in db.execute("SELECT * FROM copies")}
    for source, identifier, title, video, text in finished_videos():
        known = done.get((source, identifier))
        if known and (known["state"] == "saved" or known["tries"] >= MAX_TRIES):
            continue
        day = time.strftime("%Y-%m-%d", time.localtime(video.stat().st_mtime))
        name = "%s - %s - %s" % (day, safe_name(title), identifier[:6])
        try:
            with video.open("rb") as stream:
                sha = hashlib.file_digest(stream, "sha256").hexdigest()
            with closing(database()) as db:
                twin = db.execute("SELECT file_id FROM files WHERE sha=?", (sha,)).fetchone()
            parent = folder(connection)
            file_id = twin[0] if twin else upload(connection, parent, name + ".mp4", path=video)
            with closing(database()) as db, db:
                db.execute("INSERT OR IGNORE INTO files VALUES(?,?)", (sha, file_id))
            words = text()
            if words:
                upload(connection, parent, name + " captions.txt", text=words)
            state, problem = "saved", ""
        except (DriveProblem, FileNotFoundError, HTTPException, OSError) as trouble:
            file_id, state = "", "waiting"
            problem = str(trouble) if isinstance(trouble, DriveProblem) else "Upload did not finish."
            log.warning("Drive copy of %s %s failed: %s", source, identifier, problem)
        tries = (known["tries"] if known else 0) + (0 if state == "saved" else 1)
        if state != "saved" and tries >= MAX_TRIES:
            state = "failed"
        with closing(database()) as db, db:
            db.execute("INSERT INTO copies VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(source,identifier) DO UPDATE SET "
                       "name=excluded.name,state=excluded.state,tries=excluded.tries,file_id=excluded.file_id,"
                       "problem=excluded.problem,at=excluded.at",
                       (source, identifier, name, state, tries, file_id, problem, time.time()))
        note(problem)
        if state != "saved":
            return  # Try the rest next time rather than hammering Google.
        connection = store.get("drive", "owner") or connection


def run():
    while not stop.wait(60):
        try:
            tick()
        except Exception:
            log.exception("Drive copy round failed")
        from backend import drive_offload
        drive_offload.safely()


@router.on_event("startup")
def start():
    global worker
    if configured() and (not worker or not worker.is_alive()):
        stop.clear()
        worker = threading.Thread(target=run, daemon=True, name="drive-backup")
        worker.start()


@router.on_event("shutdown")
def shutdown():
    stop.set()
