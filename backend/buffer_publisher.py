"""Pinterest, X and TikTok posts through the owner's Buffer account.

Pinterest has not yet approved TrafficLift for automatic posting, and X charges
for posting from an app. Buffer's free plan posts to both, so each finished
Autopilot video is also handed to Buffer, which shares it right away on every
Pinterest, X or TikTok account connected there.

The Buffer key lives only in this site's private settings (BUFFER_API_KEY).
Nothing here makes or edits media: it reuses the editor-checked video and the
captions already written for the other networks.
"""
import base64
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
import zipfile
from contextlib import closing
from pathlib import Path

import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from backend import campaign_api
from backend.photo_video_api import video_guard

router = APIRouter(prefix="/api/v1/buffer")
stop = threading.Event()
worker = None
log = logging.getLogger(__name__)

API = "https://api.buffer.com"
UPLOADS = "https://uploads.buffer.com/uploads"
SERVICES = {"pinterest": "Pinterest", "twitter": "X", "tiktok": "TikTok"}
TIKTOK_TEXT = 2200
X_LIMIT = 280
X_LINK = 23  # X counts every link as 23 characters.
PIN_TITLE, PIN_TEXT = 100, 500
cache = {"until": 0.0, "org": "", "channels": []}


class BufferProblem(Exception):
    pass


def owner(request: Request):
    video_guard(request)


def key():
    return os.getenv("BUFFER_API_KEY", "").strip()


def database():
    db = sqlite3.connect(campaign_api.root() / "buffer.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS posts(
        source TEXT, identifier TEXT, channel TEXT, service TEXT, due REAL, state TEXT,
        title TEXT, text TEXT, video_path TEXT, board TEXT DEFAULT '', url TEXT DEFAULT '',
        post_id TEXT DEFAULT '', problem TEXT DEFAULT '', PRIMARY KEY(source,identifier,channel))""")
    return db


def gql(query, variables=None):
    if not key():
        raise BufferProblem("No Buffer key")
    response = requests.post(API, json={"query": query, "variables": variables or {}}, timeout=60,
                             headers={"Authorization": "Bearer " + key(), "Content-Type": "application/json"})
    if response.status_code >= 400:
        log.warning("Buffer refused a request: %s %s", response.status_code, response.text[:400])
    response.raise_for_status()
    body = response.json()
    if body.get("errors"):
        raise BufferProblem(body["errors"][0].get("message", "Buffer error"))
    return body["data"]


def channels(fresh=False):
    """Organization and the usable Pinterest and X channels, kept for ten minutes."""
    if not fresh and cache["until"] > time.time():
        return cache["org"], cache["channels"]
    orgs = gql("query { account { organizations { id } } }")["account"]["organizations"]
    if not orgs:
        raise BufferProblem("No Buffer organization")
    org = orgs[0]["id"]
    found = gql("""query($org: OrganizationId!) {
        channels(input: {organizationId: $org}) {
          id service name displayName isDisconnected isLocked
          metadata { ... on PinterestMetadata { boards { serviceId name } } }
        } }""", {"org": org})["channels"]
    usable = [c for c in found if c["service"] in SERVICES and not c.get("isDisconnected") and not c.get("isLocked")]
    cache.update(until=time.time() + 600, org=org, channels=usable)
    return org, usable


def ready():
    """True when a Buffer key is set and at least one Pinterest or X account is connected there."""
    if not key():
        return False
    try:
        return bool(channels()[1])
    except Exception:
        log.warning("Buffer channels could not be read")
        return False


@router.get("/status", dependencies=[Depends(owner)])
def status():
    if not key():
        return {"configured": False, "channels": []}
    try:
        _, found = channels(fresh=True)
    except Exception:
        return {"configured": True, "connected": False, "channels": []}
    return {"configured": True, "connected": bool(found),
            "channels": [{"network": SERVICES[c["service"]], "name": c.get("displayName") or c["name"]} for c in found]}


def choose_board(channel, wanted=""):
    boards = ((channel.get("metadata") or {}).get("boards")) or []
    if not boards:
        return ""
    preferred = os.getenv("BUFFER_PINTEREST_BOARD", "").strip().lower()
    for board in boards:
        if board["serviceId"] == wanted or (preferred and preferred in (board["name"].lower(), board["serviceId"])):
            return board["serviceId"]
    for board in boards:
        if "gift" in board["name"].lower():
            return board["serviceId"]
    return boards[0]["serviceId"]


SHOP = "keepitrealnow.com/shop"


COMIC = "keepitrealnow.com/personalized-comic-book"


def tiktok_caption(caption, product_name=""):
    """TikTok links in captions cannot be tapped and the profile has no link button yet, so drop the dead
    links and 'tap my name' lines and say plainly where to go: the shop address written in the bio."""
    keep = [line for line in caption.splitlines()
            if not re.search(r"https?://|tap my name|link on my page|link in (my )?bio", line, re.I)]
    text = "\n".join(keep).strip()
    if "comic" in product_name.lower():
        ending = "\n\nMake yours: " + COMIC + " (also in my bio)"
    else:
        ending = "\n\nShop: " + SHOP
    return (text[:TIKTOK_TEXT - len(ending)].rstrip() + ending).strip()


def x_text(hook, disclosure, link):
    """One short post: the opening line, the commission note when needed, and the counted link."""
    room = X_LIMIT - X_LINK - 2 - len(disclosure)
    hook = hook.strip()
    if len(hook) > room:
        hook = hook[:max(room - 1, 0)].rsplit(" ", 1)[0].rstrip(",.;:") + "…"
    return (hook + "\n\n" + disclosure + link).strip()


def queue_campaign(job, product_key, product_name, board="", skip_pinterest=False, when=None):
    """Hand one finished Autopilot video to every connected Pinterest and X account. Returns network names."""
    try:
        _, found = channels()
    except Exception:
        log.warning("Buffer was not reachable; this video was not sent there")
        return []
    if skip_pinterest:
        found = [c for c in found if c["service"] != "pinterest"]
    if not found:
        return []
    folder = campaign_api.root() / job
    with zipfile.ZipFile(folder / "campaign.zip") as archive:
        caption = archive.read("facebook-reels.txt").decode()
    product = {"name": product_name, "destination": "", "affiliate": False}
    with closing(campaign_api.database()) as db:
        saved = db.execute("SELECT data FROM products WHERE id=?", (product_key,)).fetchone()
    if saved:
        product = campaign_api.advertised(job, json.loads(saved["data"]))
    elif product_key == "holiday":
        product = campaign_api.HOLIDAY
    lines = [l for l in caption.splitlines() if l.strip()]
    hook = lines[0] if lines else product["name"]
    disclosure = "I earn a commission through my link. " if product.get("affiliate") else ""
    sent = []
    with closing(database()) as db, db:
        for channel in found:
            service = channel["service"]
            if service == "pinterest":
                pin_board = choose_board(channel, board)
                if not pin_board:
                    continue
                link = str(campaign_api.counted(product, "pinterest")["destination"])
                text = caption.rsplit("\n", 1)[0][:PIN_TEXT]
            elif service == "tiktok":
                # Links in TikTok captions cannot be tapped; the caption points to the profile link instead.
                pin_board, link = "", ""
                text = tiktok_caption(caption, product["name"])
            else:
                pin_board = ""
                link = str(campaign_api.counted(product, "x")["destination"])
                text = x_text(hook, disclosure, link)
            db.execute("""INSERT INTO posts(source,identifier,channel,service,due,state,title,text,video_path,board,url)
                          VALUES('campaign',?,?,?,?,'scheduled',?,?,?,?,?)
                          ON CONFLICT(source,identifier,channel) DO UPDATE SET due=excluded.due,
                          state=posts.state""",
                       (job, channel["id"], service, when or time.time(), product["name"][:PIN_TITLE], text,
                        str(folder / "video.mp4"), pin_board, link))
            sent.append(SERVICES[service])
    start()
    return sorted(set(sent), key=sent.index)


def tip_share_time(now=None):
    """Now, or 10:30 AM Pacific for a video finished overnight."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from backend import kitchen_push
    now = now or datetime.now(ZoneInfo("America/Los_Angeles"))
    hour, minute = kitchen_push.FIRST_SHARE
    return max(now, now.replace(hour=hour, minute=minute, second=0, microsecond=0)).timestamp()


def after_tip(day, job, now=None):
    """Share a finished kitchen push tip, or one the owner added himself, on TikTok and Pinterest, once each. Never raises.

    X is left out: these carry an Amazon link, and X is not on the owner's Amazon site list."""
    try:
        from backend import growth_api, growth_plan, kitchen_push
        added = day in growth_plan.ready_tips.DAYS
        if not (added or day in kitchen_push.DAYS) or not key():
            return []
        item, video = growth_plan.stock_entry(day), growth_api.root() / job / "video.mp4"
        if day in growth_plan.PRODUCT_OF:
            tip_link, amazon = growth_plan.product_link(day)
        else:
            tip_link, amazon = growth_plan.LINKS.get(day, growth_plan.SHOP_URL), day in growth_plan.LINKS
        note = growth_plan.DISCLOSURE + "\n\n" if amazon else ""
        ending = "" if added else kitchen_push.END_LINE + "\n\n"       # an added tip keeps its own caption
        due, sent = tip_share_time(now), []
        found = [c for c in channels()[1] if c["service"] in ("tiktok", "pinterest")]
        with closing(database()) as db, db:
            for channel in found:
                if channel["service"] == "pinterest":
                    boards = ((channel.get("metadata") or {}).get("boards")) or []
                    words = ("parent", "family", "kids", "book") if item["category"] == "family" else ("kitchen",)
                    board = next((b["serviceId"] for word in words for b in boards if word in b["name"].lower()), "")
                    if not board:
                        continue
                    link = tip_link
                    text = (item["caption"] + "\n\n" + note + " ".join(item["hashtags"]))[:PIN_TEXT]
                else:
                    board, link = "", ""
                    text = tiktok_caption(item["caption"] + "\n\n" + ending + note + " ".join(item["hashtags"]))
                if db.execute("""INSERT OR IGNORE INTO posts(source,identifier,channel,service,due,state,title,text,video_path,board,url)
                                 VALUES('growth',?,?,?,?,'scheduled',?,?,?,?,?)""",
                              (job, channel["id"], channel["service"], due, item["topic"][:PIN_TITLE], text,
                               str(video), board, link)).rowcount:
                    sent.append(SERVICES[channel["service"]])
        start()
        return sent
    except Exception:
        log.exception("Kitchen tip was not handed to Buffer")
        return []


def upload(path, org):
    """Store the video on Buffer's servers, which it requires before posting."""
    data = Path(path).read_bytes()
    meta = ",".join(k + " " + base64.b64encode(v.encode()).decode()
                    for k, v in (("filename", Path(path).name), ("organizationId", org), ("filetype", "video/mp4")))
    response = requests.post(UPLOADS, data=data, timeout=300, headers={
        "Authorization": "Bearer " + key(), "Tus-Resumable": "1.0.0",
        "Content-Type": "application/offset+octet-stream",
        "Upload-Length": str(len(data)), "Upload-Metadata": meta})
    if response.status_code >= 400:
        log.warning("Buffer refused the video: %s %s", response.status_code, response.text[:400])
    response.raise_for_status()
    asset = response.json()
    asset_id, state = asset.get("id"), asset.get("status", "ready")
    wait = 5
    for _ in range(12):
        if state == "ready":
            return asset_id
        if state == "failed":
            raise BufferProblem("Buffer could not read the video")
        time.sleep(wait)
        wait = min(wait * 2, 60)
        nodes = gql("""query($org: OrganizationId!, $ids: [AssetId!]!) {
            assets(input: {organizationId: $org, ids: $ids}) { edges { node { id status } } } }""",
                    {"org": org, "ids": [asset_id]})["assets"]["edges"]
        state = nodes[0]["node"]["status"] if nodes else "processing"
    raise BufferProblem("Buffer took too long with the video")


def publish(row, uploaded):
    from backend import post_safety
    platform = row['service']
    account = 'owner' if platform == 'pinterest' else row['channel']
    with closing(database()) as db:
        history = [(r['video_path'], 'buffer:' + r['source'] + ':' + r['identifier'])
                   for r in db.execute("SELECT * FROM posts WHERE service=? AND state NOT IN ('scheduled','sending')",
                                       (platform,))
                   if (r['source'], r['identifier'], r['channel']) !=
                      (row['source'], row['identifier'], row['channel']) and
                      (platform == 'pinterest' or r['channel'] == row['channel'])]
    return post_safety.send(platform, account, row['video_path'],
                            'buffer:' + row['source'] + ':' + row['identifier'],
                            lambda: _publish_once(row, uploaded), history)


def _publish_once(row, uploaded):
    org, _ = channels()
    if row["video_path"].endswith(".jpg"):
        # A picture pin from the Pinterest agent: Buffer fetches the picture from this site's public address.
        from backend import product_results
        asset = {"image": {"url": "%s/pin-art/%s" % (product_results.site(), Path(row["video_path"]).name)}}
    else:
        if row["video_path"] not in uploaded:
            uploaded[row["video_path"]] = upload(row["video_path"], org)
        asset = {"video": {"id": uploaded[row["video_path"]]}}
    post = {"channelId": row["channel"], "text": row["text"], "schedulingType": "automatic",
            "mode": "shareNow", "needsApproval": False, "source": "TrafficLift", "assets": [asset]}
    if row["service"] == "pinterest":
        post["metadata"] = {"pinterest": {"boardServiceId": row["board"], "title": row["title"], "url": row["url"]}}
    elif row["service"] == "tiktok":
        # The videos are AI-made and promote the owner's own products; TikTok labels both.
        post["metadata"] = {"tiktok": {"isAiGenerated": True, "isBrandOrganic": True}}
    result = gql("""mutation($input: CreatePostInput!) { createPost(input: $input) {
        ... on PostActionSuccess { post { id } }
        ... on MutationError { message } } }""", {"input": post})["createPost"]
    if not result.get("post"):
        raise BufferProblem(result.get("message") or "Buffer did not accept the post")
    return str(result["post"]["id"])


def tick():
    with closing(database()) as db:
        rows = [dict(r) for r in db.execute(
            "SELECT * FROM posts WHERE state='scheduled' AND due<=? ORDER BY due LIMIT 4", (time.time(),))]
    uploaded = {}
    for row in rows:
        with closing(database()) as db, db:
            claimed = db.execute("UPDATE posts SET state='sending' WHERE source=? AND identifier=? AND channel=? AND state='scheduled'",
                                 (row["source"], row["identifier"], row["channel"])).rowcount
        if not claimed:
            continue
        try:
            post_id = publish(row, uploaded)
            state, problem = "published", ""
            log.warning("BUFFERPOST published %s %s", SERVICES.get(row["service"], row["service"]), row["identifier"])
        except Exception as error:
            log.warning("Buffer post was not confirmed: %s %s", type(error).__name__, str(error)[:200])
            post_id, state, problem = "", "failed", str(error)[:300]
        with closing(database()) as db, db:
            db.execute("UPDATE posts SET state=?,post_id=?,problem=? WHERE source=? AND identifier=? AND channel=?",
                       (state, post_id, problem, row["source"], row["identifier"], row["channel"]))


def recent(limit=10):
    with closing(database()) as db:
        return [dict(r) for r in db.execute(
            "SELECT service,title,state,problem,due FROM posts ORDER BY due DESC LIMIT ?", (limit,))]


@router.get("/posts", dependencies=[Depends(owner)])
def posts():
    return [dict(r, network=SERVICES.get(r["service"], r["service"])) for r in recent(20)]


def run():
    while not stop.wait(15):
        try:
            tick()
        except Exception:
            continue


@router.on_event("startup")
def start():
    global worker
    if key() and (not worker or not worker.is_alive()):
        with closing(database()) as db, db:
            # A post cut off mid-send may already be live; leave it as failed rather than posting twice.
            db.execute("UPDATE posts SET state='failed',problem='Stopped while sending' WHERE state='sending'")
        stop.clear()
        worker = threading.Thread(target=run, daemon=True)
        worker.start()


@router.on_event("shutdown")
def shutdown():
    stop.set()


class GrowthShare(BaseModel):
    """One finished one-off stock-footage video, shared through Buffer with the owner's own words."""
    product: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=3, max_length=100)
    caption: str = Field(min_length=10, max_length=2000)
    hook: str = Field(min_length=5, max_length=200)


@router.post("/growth-video/{job}", dependencies=[Depends(owner)])
def share_growth_video(job: uuid.UUID, payload: GrowthShare):
    """Queue a ready one-off video for every connected Pinterest, X and TikTok account, once each."""
    from backend import growth_api
    video = growth_api.root() / job.hex / "video.mp4"
    with closing(growth_api.database()) as db:
        row = db.execute("SELECT status FROM videos WHERE id=?", (job.hex,)).fetchone()
    if not row or row["status"] != "ready" or not video.is_file():
        raise HTTPException(409, "That video is not ready. Nothing was sent.")
    with closing(campaign_api.database()) as db:
        saved = db.execute("SELECT data FROM products WHERE id=?", (payload.product,)).fetchone()
    if not saved:
        raise HTTPException(404, "Choose a saved product first.")
    product = json.loads(saved["data"])
    try:
        _, found = channels(fresh=True)
    except Exception:
        raise HTTPException(502, "Buffer could not be reached. Nothing was sent.")
    sent = []
    with closing(database()) as db, db:
        for channel in found:
            service = channel["service"]
            if service == "pinterest":
                board = choose_board(channel, os.getenv("BUFFER_PINTEREST_BOARD", ""))
                if not board:
                    continue
                link = str(campaign_api.counted(product, "pinterest")["destination"])
                text = payload.caption[:PIN_TEXT]
            elif service == "tiktok":
                board, link, text = "", "", tiktok_caption(payload.caption, product.get("name", ""))
            else:
                board = ""
                link = str(campaign_api.counted(product, "x")["destination"])
                text = x_text(payload.hook, "", link)
            inserted = db.execute("""INSERT OR IGNORE INTO posts(source,identifier,channel,service,due,state,title,text,video_path,board,url)
                                     VALUES('growth',?,?,?,?,'scheduled',?,?,?,?,?)""",
                                  (job.hex, channel["id"], service, time.time(), payload.title[:PIN_TITLE], text,
                                   str(video), board, link)).rowcount
            if inserted:
                sent.append(SERVICES[service])
    start()
    return {"queued": sent}
