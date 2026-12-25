"""Let the owner's private AMG Creative Studio save its backups through TrafficLift's Google Drive connection.

The studio never sees a Google sign-in. The owner links it once: signed in here, he is sent back to the studio with a
one-time code, and the studio's server swaps that code for the right to use its own key. TrafficLift keeps only a hash
of that key. With it the studio can do one thing: open an upload into the "AMG Creative Studio" folder. It cannot list,
read, move or delete anything, and it cannot touch files outside that folder. Google's "drive.file" permission limits
both sites to files TrafficLift made.
"""
import hashlib
import html
import re
import secrets
import threading
import time
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from backend import drive_backup as drive, publishing_store as store
from backend.photo_video_api import video_guard

router = APIRouter(prefix="/api/v1/studio-drive")
# The studio is private, so this public code holds only a fingerprint of its address.
STUDIO = "b9a27db1453d87869a1f313389995b39aa577e5c64a4f0cd143abe852949851d"
FOLDER_NAME = "AMG Creative Studio"
BIGGEST = 500 * 1024 * 1024
A_DAY = 400
KINDS = r"^(video/(mp4|webm)|audio/[a-z0-9.+-]{2,20}|image/jpeg|application/json)$"
lock = threading.Lock()


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Claim(BaseModel):
    code: str = Field(min_length=20, max_length=100)
    key_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class File(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    mime: str = Field(pattern=KINDS)
    size: int = Field(ge=1, le=BIGGEST)
    replace: str = Field(default="", pattern=r"^[A-Za-z0-9_-]{0,100}$")


@router.get("/link")
def link(request: Request, back: str = "", state: str = "", again: int = 0):
    if digest(back) != STUDIO or not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", state):
        raise HTTPException(400, "Start from the Connect button in AMG Creative Studio.")
    try:
        video_guard(request)
    except HTTPException:
        # The owner's cookie is not sent on a click that starts on another site, so ask once more from a page of our own.
        if not again:
            here = "/api/v1/studio-drive/link?" + urlencode({"back": back, "state": state, "again": 1})
            return HTMLResponse('<meta name="viewport" content="width=device-width"><h1>Save studio backups to your Google Drive?</h1>'
                                '<p>AMG Creative Studio will be able to add files to its own folder. Nothing else.</p>'
                                '<p><a href="%s">Yes, connect it</a></p>' % html.escape(here), status_code=401,
                                headers={"X-Frame-Options": "DENY", "Cache-Control": "no-store"})
        return HTMLResponse('<p><a href="/owner">Open TrafficLift</a> on this device and sign in first. '
                            'Then press Connect in the studio again.</p>', status_code=401)
    if not store.get("drive", "owner"):
        return HTMLResponse("<p>Connect Google Drive on TrafficLift's Growth page first.</p>", status_code=409)
    code = secrets.token_urlsafe(32)
    store.put("studio_code", "owner", {"hash": digest(code), "expires_at": time.time() + 300})
    answer = RedirectResponse(back + "/drive/linked?" + urlencode({"code": code, "state": state}), status_code=303)
    answer.headers["Cache-Control"] = "no-store"
    answer.headers["Referrer-Policy"] = "no-referrer"
    return answer


@router.post("/claim")
def claim(payload: Claim):
    waiting = store.pop("studio_code", "owner")         # one try only: a wrong guess uses the code up
    if not waiting or waiting["expires_at"] < time.time() or not secrets.compare_digest(waiting["hash"], digest(payload.code)):
        raise HTTPException(403, "That link has expired. Press Connect again.")
    store.put("studio_key", "owner", {"hash": payload.key_hash, "at": time.time()})
    return {"connected": True}


def studio(request):
    known = store.get("studio_key", "owner")
    given = request.headers.get("authorization", "")
    if not known or not given.startswith("Bearer ") or not secrets.compare_digest(known["hash"], digest(given[7:])):
        raise HTTPException(401, "The studio is not connected.")


def folder_link():
    folder = (store.get("drive", "owner") or {}).get("studio_folder")
    return "https://drive.google.com/drive/folders/" + folder if folder else ""


@router.get("/status")
def status(request: Request):
    studio(request)
    connection = store.get("drive", "owner")
    return JSONResponse({"connected": bool(connection), "folder": folder_link(),
                         "problem": (connection or {}).get("problem", "")}, headers={"Cache-Control": "no-store"})


def folder(connection):
    """The studio's own folder, made once and remembered."""
    known = connection.get("studio_folder")
    if known:
        try:
            found = drive.check(drive.youtube.call("GET", drive.FILES + "/" + known, headers=drive.headers(connection),
                                                   params={"fields": "id,trashed"}), "find the studio folder")
            if not found.get("trashed"):
                return known
        except FileNotFoundError:
            pass
    made = drive.check(drive.youtube.call("POST", drive.FILES, headers=drive.headers(connection), params={"fields": "id"},
                                          json={"name": FOLDER_NAME, "mimeType": drive.FOLDER_TYPE}), "make the studio folder")
    current = store.get("drive", "owner")
    if current:
        store.put("drive", "owner", {**current, "studio_folder": made["id"]})
    return made["id"]


def within_the_day():
    today = time.strftime("%Y-%m-%d", time.gmtime())
    used = store.get("studio_uploads", "owner") or {}
    count = used.get("count", 0) if used.get("day") == today else 0
    if count >= A_DAY:
        raise HTTPException(429, "The studio has saved a lot today. It will carry on tomorrow.")
    store.put("studio_uploads", "owner", {"day": today, "count": count + 1})


@router.post("/file")
def file(payload: File, request: Request):
    """Open one upload. The studio's page then sends the file straight to Google, not through this site."""
    studio(request)
    origin = request.headers.get("x-studio-origin", "")
    if digest(origin) != STUDIO:
        raise HTTPException(400, "Unknown studio address.")
    with lock:
        within_the_day()
        connection = drive.credentials()
        if not connection:
            raise HTTPException(409, "Google Drive needs to be connected again in TrafficLift.")
        try:
            parent = folder(connection)
            meta, address, method = {"name": drive.safe_file(payload.name)}, drive.UPLOAD, "POST"
            if payload.replace:
                try:
                    old = drive.check(drive.youtube.call("GET", drive.FILES + "/" + payload.replace,
                                                         headers=drive.headers(connection),
                                                         params={"fields": "id,trashed,parents"}), "find the last backup")
                    if parent in old.get("parents", []) and not old.get("trashed"):
                        address, method = drive.UPLOAD + "/" + payload.replace, "PATCH"
                except FileNotFoundError:
                    pass                                # it was deleted: save a new one
            if method == "POST":
                meta["parents"] = [parent]
            start = drive.youtube.call(method, address, params={"uploadType": "resumable", "fields": "id"}, json=meta,
                                       headers={**drive.headers(connection), "Origin": origin,
                                                "Content-Type": "application/json; charset=UTF-8",
                                                "X-Upload-Content-Type": payload.mime,
                                                "X-Upload-Content-Length": str(payload.size)})
            if start.status_code != 200:
                drive.check(start, "start the upload")
        except (drive.DriveProblem, FileNotFoundError) as trouble:
            raise HTTPException(502, str(trouble))
    place = start.headers.get("Location", "")
    if urlsplit(place).scheme != "https" or urlsplit(place).hostname != "www.googleapis.com":
        raise HTTPException(502, "Google Drive gave an unexpected upload address.")
    return JSONResponse({"upload": place, "folder": "https://drive.google.com/drive/folders/" + parent},
                        headers={"Cache-Control": "no-store"})
