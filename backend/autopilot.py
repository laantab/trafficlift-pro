"""Autopilot: one new campaign video per product per day, or once a week, posted to Pinterest,
YouTube Shorts, Facebook and/or Instagram.

Every video still passes the campaign editor before it can be queued. A video
the editor holds, or any posting problem, pauses that product's Autopilot until
the owner turns it back on.

The owner's own finished commercial can also take a turn: it goes out through the
same steps in place of that day's new video, then comes back every few days.
"""
import json
import shutil
import sqlite3
import threading
import time
import uuid
import zipfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend import campaign_api, facebook_publisher, instagram_publisher, pinterest_queue

router = APIRouter(prefix="/api/v1/autopilot")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
stop = threading.Event()
worker = None
KEEP_DAYS = 7


RETRYING = "The site restarted while making a video. Trying once more now…"


def database():
    db = sqlite3.connect(campaign_api.root() / "autopilot.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS plans(
        product TEXT PRIMARY KEY, board TEXT, board_name TEXT, minute INTEGER, zone TEXT,
        enabled INTEGER, last_day TEXT DEFAULT '', job TEXT DEFAULT '', note TEXT DEFAULT '',
        last_job TEXT DEFAULT '')""")
    db.execute("CREATE TABLE IF NOT EXISTS runs(job TEXT PRIMARY KEY, product TEXT, made REAL)")
    have = {row[1] for row in db.execute("PRAGMA table_info(plans)")}
    for column, kind in (("pinterest", "INTEGER DEFAULT 1"), ("youtube", "INTEGER DEFAULT 0"),
                         ("kids", "INTEGER DEFAULT 0"), ("synthetic", "INTEGER DEFAULT 0"),
                         ("facebook", "INTEGER DEFAULT 0"), ("weekday", "INTEGER DEFAULT -1"),
                         ("instagram", "INTEGER DEFAULT 0")):
        if column not in have:
            db.execute(f"ALTER TABLE plans ADD COLUMN {column} {kind}")
    db.execute("""CREATE TABLE IF NOT EXISTS commercials(
        product TEXT PRIMARY KEY, media TEXT, title TEXT, captions TEXT, synthetic INTEGER,
        every INTEGER, uses INTEGER DEFAULT 0, last_day TEXT DEFAULT '', job TEXT DEFAULT '')""")
    return db


def product_names():
    with closing(campaign_api.database()) as db:
        import json
        names = {row["id"]: json.loads(row["data"])["name"] for row in db.execute("SELECT * FROM products")}
    names["holiday"] = campaign_api.HOLIDAY["name"]
    return names


def video_name(plan):
    """What to call the plan's finished video: its product, or the special edition it was made for."""
    return campaign_api.advertised(plan["job"], {"name": product_names().get(plan["product"], "Video")})["name"]


class Plan(BaseModel):
    product: str = Field(min_length=1, max_length=40)
    board: str = Field(default="", pattern=r"^[0-9]{0,30}$")
    time: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    zone: str = Field(min_length=1, max_length=64)
    enabled: bool
    pinterest: bool = True
    youtube: bool = False
    facebook: bool = False
    instagram: bool = False
    # The channel owner's standing YouTube declarations for these videos.
    kids: bool = False
    synthetic: bool = False
    # -1 posts every day. 0 to 6 posts once a week, on Monday (0) to Sunday (6).
    weekday: int = Field(default=-1, ge=-1, le=6)


@router.get("", dependencies=[Depends(pinterest_queue.owner)])
def plans():
    names = product_names()
    with closing(database()) as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM plans ORDER BY rowid")]
    for row in rows:
        row["name"] = names.get(row["product"], "Removed product")
        row["time"] = "%02d:%02d" % divmod(row.pop("minute"), 60)
        for flag in ("enabled", "pinterest", "youtube", "facebook", "instagram", "kids", "synthetic"):
            row[flag] = bool(row[flag])
        row.pop("job")
        row.pop("last_job")
    return rows


@router.get("/latest-videos", dependencies=[Depends(pinterest_queue.owner)])
def latest_videos():
    """Each product's newest finished Autopilot video, for posting by hand where automatic posting is not allowed yet."""
    names = product_names()
    with closing(database()) as db:
        runs = [dict(r) for r in db.execute("SELECT job, product, made FROM runs ORDER BY made DESC")]
    newest = {}
    with closing(campaign_api.database()) as db:
        for run in runs:
            if run["product"] in newest:
                continue
            row = db.execute("SELECT status FROM jobs WHERE id=?", (run["job"],)).fetchone()
            if row and row[0] == "ready" and (campaign_api.root() / run["job"] / "video.mp4").is_file():
                newest[run["product"]] = {"product": run["product"], "name": names.get(run["product"], "Removed product"),
                                          "job": run["job"], "made": run["made"]}
    return list(newest.values())


@router.post("", dependencies=[Depends(pinterest_queue.owner)])
def save_plan(plan: Plan):
    return save(plan)


def save(plan, now=None):
    if plan.product not in product_names():
        raise HTTPException(404, "Choose a saved product.")
    try:
        zone = ZoneInfo(plan.zone)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, "This device's time zone was not recognized.")
    if not plan.pinterest and not plan.youtube and not plan.facebook and not plan.instagram:
        raise HTTPException(422, "Choose Pinterest, YouTube Shorts, Facebook, Instagram, or a combination.")
    board = {"id": "", "name": ""}
    if plan.pinterest:
        board = next((b for b in pinterest_queue.board_list() if b["id"] == plan.board), None)
        if not board:
            raise HTTPException(422, "Choose a board on the connected account.")
    if plan.youtube:
        from backend import youtube_publisher
        if not youtube_publisher.credentials().get("channel_id"):
            raise HTTPException(409, "Choose your YouTube channel in Launch Studio first.")
    if plan.facebook and not facebook_publisher.page():
        raise HTTPException(409, "Connect your Facebook Page first.")
    if plan.instagram and not instagram_publisher.account():
        raise HTTPException(409, "Connect your Instagram account first.")
    hour, minute = map(int, plan.time.split(":"))
    local = (now or datetime.now(timezone.utc)).astimezone(zone)
    with closing(database()) as db, db:
        before = db.execute("SELECT enabled,last_day FROM plans WHERE product=?", (plan.product,)).fetchone()
        last_day = before["last_day"] if before else ""
        if plan.enabled and not (before and before["enabled"]) and local.hour*60 + local.minute >= hour*60 + minute:
            # Turned on after today's posting time: the first video goes out on the next posting day.
            last_day = local.strftime("%Y-%m-%d")
        note = "Off." if not plan.enabled else ("On. A new video posts each day at this time." if plan.weekday < 0
                                               else "On. A new video posts every %s at this time." % DAYS[plan.weekday])
        db.execute("""INSERT INTO plans(product,board,board_name,minute,zone,enabled,note,pinterest,youtube,facebook,kids,synthetic,last_day,weekday,instagram)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                      ON CONFLICT(product) DO UPDATE SET board=excluded.board, board_name=excluded.board_name,
                      minute=excluded.minute, zone=excluded.zone, enabled=excluded.enabled, note=excluded.note,
                      pinterest=excluded.pinterest, youtube=excluded.youtube, facebook=excluded.facebook,
                      kids=excluded.kids, synthetic=excluded.synthetic, last_day=excluded.last_day,
                      weekday=excluded.weekday, instagram=excluded.instagram""",
                   (plan.product, board["id"], board["name"], hour*60+minute, plan.zone, int(plan.enabled),
                    note, int(plan.pinterest), int(plan.youtube), int(plan.facebook), int(plan.kids),
                    int(plan.synthetic), last_day, plan.weekday, int(plan.instagram)))
    start()
    return plans()


class Commercial(BaseModel):
    product: str = Field(min_length=1, max_length=40)
    media: str = Field(pattern=r"^[0-9a-f]{64}$")   # from "Post my own video"
    title: str = Field(min_length=1, max_length=100)
    # A new set of words each time it comes around, so no network sees the same post twice in a row.
    captions: list[str] = Field(min_length=1, max_length=10)
    synthetic: bool = False
    every: int = Field(default=7, ge=2, le=60)
    now: bool = False


@router.get("/commercials", dependencies=[Depends(pinterest_queue.owner)])
def commercials():
    with closing(database()) as db:
        rows = [dict(r) for r in db.execute("SELECT product,title,every,uses,last_day FROM commercials")]
    names = product_names()
    return [{**r, "name": names.get(r["product"], "Removed product")} for r in rows]


@router.post("/commercial", dependencies=[Depends(pinterest_queue.owner)])
def save_commercial(ad: Commercial):
    """Put the owner's own video in a product's rotation. With now, it is the next post."""
    from backend import publishing_store as store
    media = store.get("media", ad.media)
    if not media or media["product"].get("id") != "owner-" + ad.product:
        raise HTTPException(404, "Load the video for this product first.")
    captions = [c.strip() for c in ad.captions]
    if any(not 1 <= len(c) <= 600 or "http" in c.lower() for c in captions):
        raise HTTPException(422, "Write 1 to 600 characters for each caption. The product link is added for you.")
    with closing(database()) as db, db:
        plan = db.execute("SELECT * FROM plans WHERE product=?", (ad.product,)).fetchone()
        if not plan or not plan["enabled"]:
            raise HTTPException(409, "Turn on Autopilot for this product first.")
        if ad.now and plan["job"]:
            raise HTTPException(409, "Another video is being made for this product. Try again shortly.")
        db.execute("""INSERT INTO commercials(product,media,title,captions,synthetic,every) VALUES(?,?,?,?,?,?)
                      ON CONFLICT(product) DO UPDATE SET title=excluded.title, captions=excluded.captions,
                      synthetic=excluded.synthetic, every=excluded.every,
                      uses=CASE WHEN commercials.media=excluded.media THEN commercials.uses ELSE 0 END,
                      last_day=CASE WHEN commercials.media=excluded.media THEN commercials.last_day ELSE '' END,
                      media=excluded.media""",
                   (ad.product, ad.media, ad.title.strip(), json.dumps(captions), int(ad.synthetic), ad.every))
    if ad.now:
        day = datetime.now(ZoneInfo(plan["zone"])).strftime("%Y-%m-%d")
        prepare_commercial(ad.product)
        update(ad.product, last_day=day, note="Sending your commercial…")
    start()
    return commercials()


@router.post("/commercial/{product}/remove", dependencies=[Depends(pinterest_queue.owner)])
def remove_commercial(product: str):
    with closing(database()) as db, db:
        db.execute("DELETE FROM commercials WHERE product=?", (product,))
    return commercials()


def commercial_due(product, day):
    with closing(database()) as db:
        row = db.execute("SELECT * FROM commercials WHERE product=?", (product,)).fetchone()
    if not row:
        return False
    return not row["last_day"] or (datetime.fromisoformat(day) - datetime.fromisoformat(row["last_day"])).days >= row["every"]


def prepare_commercial(product):
    """Set the owner's video out as a finished campaign, so every network posts it the usual way."""
    from backend import campaign_editor, drive_backup
    from backend import publishing_store as store
    with closing(database()) as db:
        ad = dict(db.execute("SELECT * FROM commercials WHERE product=?", (product,)).fetchone())
    media = store.get("media", ad["media"])
    source = campaign_api.studio.storage() / "publishing" / "media" / ((media or {}).get("media_hash", "") + ".mp4")
    if not media or not source.is_file():
        raise HTTPException(409, "your commercial's file is missing. Load it again.")
    with closing(campaign_api.database()) as db:
        details = json.loads(db.execute("SELECT data FROM products WHERE id=?", (product,)).fetchone()["data"])
    link = str(campaign_api.counted(details, "video")["destination"])
    captions = json.loads(ad["captions"])
    words = captions[ad["uses"] % len(captions)]
    disclosure = "I earn a commission through this link. " if details.get("affiliate") else ""
    # The opening line stays first and the link last: Buffer and Pinterest read the caption that way.
    first, _, rest = words.partition("\n")
    text = "\n\n".join(p for p in (first.strip(), rest.strip(), (disclosure + details["name"]).strip()) if p) + "\n" + link
    job = uuid.uuid4().hex
    folder = campaign_api.root() / job
    folder.mkdir()
    shutil.copyfile(source, folder / "video.mp4")
    with zipfile.ZipFile(folder / "campaign.zip", "w") as archive:
        for network in ("facebook-reels", "instagram-reels", "tiktok"):
            archive.writestr(network + ".txt", text)
    (folder / "shorts.json").write_text(json.dumps({"format": "Commercial", "title": ad["title"], "hook": first.strip(),
                                                    "description": text}), encoding="utf-8")
    campaign_editor.receipt(folder, 0, 0)
    with closing(campaign_api.database()) as db, db:
        db.execute("INSERT INTO jobs VALUES(?,?,-1,'ready')", (job, product))   # -1: not one of the made openings
    with closing(drive_backup.database()) as db, db:
        # The upload itself is already copied to Drive once; do not copy it again for every turn.
        db.execute("INSERT OR IGNORE INTO copies(source,identifier,name,state,at) VALUES('campaign',?,?,'saved',?)",
                   (job, ad["title"], time.time()))
    with closing(database()) as db, db:
        db.execute("INSERT INTO runs VALUES(?,?,?)", (job, product, time.time()))
        db.execute("UPDATE commercials SET job=? WHERE product=?", (job, product))
        db.execute("UPDATE plans SET job=? WHERE product=?", (job, product))
    return job


def update(product, **fields):
    with closing(database()) as db, db:
        db.execute("UPDATE plans SET " + ",".join(k+"=?" for k in fields) + " WHERE product=?",
                   (*fields.values(), product))


WAITING = "Waiting: today's video limit is used up. It resets at midnight UTC, then this video is made."


def pause(product, reason):
    update(product, enabled=0, job="", note="Paused: " + reason)


def clear_old_videos():
    """Free space by removing Autopilot videos that finished posting a week ago."""
    with closing(database()) as db:
        old = [r["job"] for r in db.execute("SELECT job FROM runs WHERE made<?", (time.time()-KEEP_DAYS*86400,))]
    from backend import drive_backup
    from backend import publishing_store as store
    try:
        connected = bool(store.get("drive", "owner"))
    except HTTPException:
        connected = False
    for job in old:
        if connected and (campaign_api.root()/job/"video.mp4").is_file():
            with closing(drive_backup.database()) as db:
                if not db.execute("SELECT 1 FROM copies WHERE source='campaign' AND identifier=? AND state='saved'",
                                  (job,)).fetchone():
                    continue        # never the only copy: wait until Google Drive has it
        with closing(pinterest_queue.database()) as db:
            waiting = db.execute("SELECT 1 FROM pins WHERE campaign=? AND state NOT IN ('published and tracked','failed')",
                                 (job,)).fetchone()
        if waiting:
            continue
        with closing(facebook_publisher.database()) as db:
            waiting = db.execute("SELECT 1 FROM reels WHERE source='campaign' AND identifier=? "
                                 "AND state NOT IN ('published and tracked','failed')", (job,)).fetchone()
        if waiting:
            continue
        with closing(instagram_publisher.database()) as db:
            waiting = db.execute("SELECT 1 FROM reels WHERE source='campaign' AND identifier=? "
                                 "AND state NOT IN ('published and tracked','failed')", (job,)).fetchone()
        if waiting:
            continue
        shutil.rmtree(campaign_api.root()/job, ignore_errors=True)
        with closing(campaign_api.database()) as db, db:
            db.execute("DELETE FROM jobs WHERE id=?", (job,))
        with closing(database()) as db, db:
            db.execute("DELETE FROM runs WHERE job=?", (job,))


def tick(now=None):
    now = now or datetime.now(timezone.utc)
    with closing(database()) as db:
        active = [dict(r) for r in db.execute("SELECT * FROM plans WHERE enabled=1")]
    for plan in active:
        product = plan["product"]
        try:
            if plan["last_job"]:
                with closing(pinterest_queue.database()) as db:
                    pin = db.execute("SELECT state FROM pins WHERE campaign=?", (plan["last_job"],)).fetchone()
                if pin and pin[0] in ("failed", "check board"):
                    update(product, last_job="")
                    pause(product, "Pinterest did not confirm the last video. Check the Pinterest connection.")
                    continue
                if plan["youtube"]:
                    from backend import publishing_api
                    short = publishing_api.campaign_job(plan["last_job"])
                    if short and short["state"] in ("failed", "needs_attention"):
                        update(product, last_job="")
                        pause(product, "YouTube did not confirm the last video. Open Launch Studio to check it.")
                        continue
                if plan["facebook"]:
                    reel_state = facebook_publisher.status_for("campaign", plan["last_job"])
                    if reel_state in ("failed", "check feed"):
                        update(product, last_job="")
                        pause(product, "Facebook did not confirm the last video. Check the Facebook connection.")
                        continue
                if plan["instagram"]:
                    reel_state = instagram_publisher.status_for("campaign", plan["last_job"])
                    if reel_state in ("failed", "check profile"):
                        update(product, last_job="")
                        pause(product, "Instagram did not confirm the last video. Check the Instagram connection.")
                        continue
            if plan["job"]:
                with closing(campaign_api.database()) as db:
                    row = db.execute("SELECT status FROM jobs WHERE id=?", (plan["job"],)).fetchone()
                status = row[0] if row else "failed"
                if status == "rendering":
                    continue
                if status != "ready":
                    pause(product, "the video editor stopped today's video. Nothing was posted."
                          if status == "held" else "today's video could not be made. Nothing was posted.")
                    continue
                sent = []
                with closing(database()) as db:
                    ad = db.execute("SELECT * FROM commercials WHERE product=? AND job=?", (product, plan["job"])).fetchone()
                # YouTube takes one copy of a video, so a commercial goes there only the first time.
                if plan["youtube"] and not (ad and ad["uses"]):
                    from backend import publishing_api
                    publishing_api.queue_campaign_short(uuid.UUID(plan["job"]), publishing_api.CampaignShort(
                        visibility="public", made_for_kids=bool(plan["kids"]),
                        synthetic_media=bool(ad["synthetic"] if ad else plan["synthetic"]), confirm=True))
                    sent.append("YouTube Shorts")
                if plan["pinterest"]:
                    pinterest_queue.schedule(uuid.UUID(plan["job"]), pinterest_queue.Schedule(
                        board=plan["board"], when=now + timedelta(seconds=60)))
                    sent.append("Pinterest")
                if plan["facebook"]:
                    with zipfile.ZipFile(campaign_api.root() / plan["job"] / "campaign.zip") as archive:
                        caption = archive.read("facebook-reels.txt").decode()
                    facebook_publisher.queue("campaign", plan["job"], video_name(plan),
                                             caption, campaign_api.root() / plan["job"] / "video.mp4",
                                             when=time.time() + 60)
                    sent.append("Facebook")
                if plan["instagram"]:
                    with zipfile.ZipFile(campaign_api.root() / plan["job"] / "campaign.zip") as archive:
                        caption = archive.read("instagram-reels.txt").decode()
                    instagram_publisher.queue("campaign", plan["job"], video_name(plan),
                                              caption, campaign_api.root() / plan["job"] / "video.mp4",
                                              when=time.time() + 60)
                    sent.append("Instagram")
                try:
                    from backend import buffer_publisher
                    if buffer_publisher.key():
                        # Pinterest and X through Buffer. Skip Buffer's Pinterest when Pinterest is posted directly.
                        sent += [name for name in buffer_publisher.queue_campaign(
                            plan["job"], plan["product"], video_name(plan),
                            board=plan["board"], skip_pinterest=bool(plan["pinterest"]),
                            when=time.time() + 60) if name not in sent]
                except Exception:
                    pass  # Buffer trouble never stops the other networks.
                update(product, job="", last_job=plan["job"],
                       note="Sent " + ("your commercial" if ad else "a new video") + " to " + " and ".join(sent) + " on " + plan["last_day"] + ".")
                if ad:
                    with closing(database()) as db, db:
                        db.execute("UPDATE commercials SET uses=uses+1, last_day=?, job='' WHERE product=?",
                                   (plan["last_day"], product))
                continue
            local = now.astimezone(ZoneInfo(plan["zone"]))
            day = local.strftime("%Y-%m-%d")
            if plan["last_day"] == day or local.hour*60 + local.minute < plan["minute"]:
                continue
            if plan["weekday"] >= 0 and local.weekday() != plan["weekday"]:
                continue
            clear_old_videos()
            if commercial_due(product, day):
                prepare_commercial(product)
                update(product, last_day=day, note="Sending your commercial…")
                continue
            job = uuid.uuid4().hex
            try:
                campaign_api.launch(product, job, rotate=True)
            except HTTPException as busy:
                if "rendering" in str(busy.detail):
                    continue  # Another video is being made; try again shortly.
                if busy.status_code == 429:
                    # The day's video limit is used up. Wait for it to reset; never turn the product off for it.
                    if plan["note"] != WAITING:
                        update(product, note=WAITING)
                    continue
                raise
            with closing(database()) as db, db:
                db.execute("INSERT INTO runs VALUES(?,?,?)", (job, product, time.time()))
            update(product, last_day=day, job=job,
                   note=RETRYING if plan["note"] == RETRYING else "Making today's video…")
        except HTTPException as problem:
            if "already has an approved upload" in str(problem.detail):
                # The same video was posted before. Skip today rather than stopping the product.
                update(product, job="", note="Skipped today: the video matched one already posted. The next one posts tomorrow.")
                continue
            pause(product, str(problem.detail))
        except Exception:
            pause(product, "something went wrong. Nothing was posted.")


def run():
    while not stop.wait(30):
        try:
            tick()
        except Exception:
            pass
        try:
            from backend import ad_agent
            ad_agent.tick()
        except Exception:
            pass
        try:
            from backend import pinterest_agent
            pinterest_agent.tick()
        except Exception:
            pass
        try:
            from backend import auto_blog
            auto_blog.tick()
        except Exception:
            pass
        try:
            from backend import auto_guide
            auto_guide.tick()
        except Exception:
            pass
        try:
            from backend import comment_replies
            comment_replies.tick()
        except Exception:
            continue


@router.on_event("startup")
def start():
    global worker
    # Look without creating folders, so a site that never used Autopilot is untouched.
    if not (campaign_api.studio.storage()/"campaigns"/"autopilot.sqlite").exists():
        return
    if not worker or not worker.is_alive():
        # A video being made when the site restarted cannot finish.
        with closing(database()) as db, db:
            for row in db.execute("SELECT product, note FROM plans WHERE job!='' AND enabled=1").fetchall():
                if row["note"] == RETRYING:  # already tried once; a second restart means wait
                    db.execute("UPDATE plans SET job='', note=? WHERE product=?",
                               ("The site restarted twice while making a video. The next one posts on the next posting day.", row[0]))
                else:
                    db.execute("UPDATE plans SET job='', last_day='', note=? WHERE product=?", (RETRYING, row[0]))
        stop.clear()
        worker = threading.Thread(target=run, daemon=True)
        worker.start()


@router.on_event("shutdown")
def shutdown():
    stop.set()
