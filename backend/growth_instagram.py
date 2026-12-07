"""Instagram Reels for the 30-day plan: the same daily video, on the connected account.

Mirrors the plan's Facebook posting and goes through the same Instagram queue
as an Autopilot Reel. Each plan day is posted at most once.
"""
from contextlib import closing
import datetime
import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend import growth_api, growth_plan as growth, instagram_publisher
from backend import photo_video_api as studio
from backend.campaign_editor import verified

router = APIRouter()
log = logging.getLogger(__name__)


def database():
    db = growth_api.database()
    db.execute("CREATE TABLE IF NOT EXISTS instagram_reels "
               "(day INTEGER PRIMARY KEY, video TEXT NOT NULL, queued TEXT NOT NULL)")
    return db


def connection():
    """The connected Instagram account, or None when it is not ready to post."""
    return instagram_publisher.account()


def post(day, video):
    """Queue one plan video as an Instagram Reel. Raises HTTPException when it cannot."""
    if not connection():
        raise HTTPException(409, "Connect your Instagram account first.")
    folder = growth_api.root() / video
    with closing(database()) as db, db:
        if db.execute("SELECT 1 FROM instagram_reels WHERE day=?", (day,)).fetchone():
            raise HTTPException(409, "This day's video is already on its way to Instagram.")
        row = db.execute("SELECT day FROM videos WHERE id=? AND status='ready'", (video,)).fetchone()
    if not row or row["day"] != day or not verified(folder, "video"):
        raise HTTPException(409, "This day has no checked video yet. Make the video first.")
    item = growth.stock_entry(day) or growth.entry(day)
    # Links in an Instagram caption cannot be tapped, so point people to the profile link too.
    description = (item["caption"] + growth.link_note(day) + "\n\n" + " ".join(item["hashtags"])
                   + "\n\nLink in profile, or visit " + growth.SHOP_URL)
    instagram_publisher.queue("growth", video, item["topic"], description, folder / "video.mp4")
    with closing(database()) as db, db:
        db.execute("INSERT OR IGNORE INTO instagram_reels VALUES (?,?,?)",
                   (day, video, datetime.datetime.now().isoformat()))


def after_video(day, video):
    """Called when a plan video passes its checks. Never raises."""
    try:
        with closing(database()) as db:
            on = growth_api.setting(db, "instagram_auto") == "1"
        if on and connection():
            post(day, video)
    except HTTPException as waiting:
        log.info("Plan Instagram Reel not queued: %s", waiting.detail)
    except Exception:
        log.exception("Plan Instagram Reel could not be queued")


def catch_up():
    """Post today's video if it was made before automatic posting could send it. Never raises."""
    try:
        if not (studio.storage() / "growth" / "growth.sqlite").exists():
            return
        with closing(database()) as db, db:
            if growth_api.setting(db, "instagram_auto") != "1" or not growth_api.setting(db, "start"):
                return
            day = growth_api.todays_day(db)
            if db.execute("SELECT 1 FROM instagram_reels WHERE day=?", (day,)).fetchone():
                return
            row = db.execute("SELECT id FROM videos WHERE day=? AND status='ready' ORDER BY made DESC",
                             (day,)).fetchone()
        if row and connection():
            post(day, row["id"])
    except HTTPException as waiting:
        log.info("Plan Instagram Reel not queued: %s", waiting.detail)
    except Exception:
        log.exception("Plan Instagram Reel catch-up failed")


@router.get("/api/v1/growth/instagram")
def read(request: Request):
    studio.video_guard(request)
    found = connection()
    with closing(database()) as db, db:
        auto = growth_api.setting(db, "instagram_auto") == "1"
        rows = [dict(row) for row in db.execute("SELECT * FROM instagram_reels ORDER BY day")]
    reels = [{"day": row["day"], "video": row["video"], "topic": growth.entry(row["day"])["topic"],
              "state": instagram_publisher.status_for("growth", row["video"]) or "unknown"} for row in rows]
    return {"configured": instagram_publisher.configured(), "connected": bool(found),
            "username": (found or {}).get("username"), "auto": auto, "reels": reels}


class Auto(BaseModel):
    auto: bool


@router.post("/api/v1/growth/instagram/settings")
def save(payload: Auto, request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('instagram_auto',?)", ("1" if payload.auto else "0",))
    return {"auto": payload.auto}


class Day(BaseModel):
    day: int = Field(ge=1, le=growth.DAYS)


@router.post("/api/v1/growth/instagram/post")
def post_now(payload: Day, request: Request):
    studio.video_guard(request)
    with closing(database()) as db:
        row = db.execute("SELECT id FROM videos WHERE day=? AND status='ready' ORDER BY made DESC",
                         (payload.day,)).fetchone()
    if not row:
        raise HTTPException(409, "This day has no checked video yet. Make the video first.")
    post(payload.day, row["id"])
    return {"queued": True}
