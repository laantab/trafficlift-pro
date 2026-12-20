"""Automatic answers to comments on YouTube videos and Facebook Page posts (owner's go-ahead, 19 Dec 2026).

Every two hours it reads new comments from the last week and answers only two simple kinds by itself:
- "where can I buy it / how much / link?"  -> a short answer with the product link from that video or post
  (with the Amazon or Temu disclosure when the link needs one);
- a short thank-you or compliment with no question -> a short thank-you.
Every other question, and anything angry, about money back, health or the law, is never answered by itself:
it goes to the owner in the daily email. One answer per comment thread, never to a thread someone
already answered, never to the owner's own comments, at most MAX_A_DAY answers a day.

Answering needs one extra permission on each platform (YouTube: manage comments; Facebook: manage
engagement). Until the owner reconnects with it, comments are still read and listed in the email.
"""
from contextlib import closing
import datetime
import logging
import re
import sqlite3
import time

import requests
from fastapi import APIRouter, Request
from pydantic import BaseModel

log = logging.getLogger(__name__)
router = APIRouter()
EVERY = 2 * 3600
MAX_A_DAY = 15
WEEK = 7 * 86400
YT_REPLY_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"   # same as youtube_publisher.ANSWER_SCOPE
FB_REPLY_SCOPES = {"pages_read_user_content", "pages_manage_engagement"}
SITE = "https://keepitrealnow.com/"

TOUCHY = re.compile(r"\b(scam|fake|fraud|refund|money back|charge[d]?|complain|lawsuit|sue|lawyer|legal|hate|stupid|"
                    r"idiot|ugly|worst|terrible|garbage|trash|report|police|doctor|medic\w*|diagnos\w*|pregnan\w*|"
                    r"suicid\w*|kill|die|dead|abuse|drug\w*|dose|allerg\w*|sick)\b", re.I)
BUY = re.compile(r"\b(price|cost|how much|buy|purchase|order|link|where (can|do) i (get|find|buy)|"
                 r"where to (get|buy|find)|available|sell(ing)?|get (one|it|this))\b|\$", re.I)
PRAISE = re.compile(r"\b(thanks?|thank you|love|great|awesome|amazing|nice|cool|beautiful|helpful|wonderful|"
                    r"good (idea|tip|info)|so true|well said)\b|[❤🔥👍👏🙏💯😍]", re.I)
LINK = re.compile(r"https?://[^\s<>\"')]+")
GOOD_LINK = re.compile(r"keepitrealnow\.com/go/|payhip\.com/|amazon\.com/|amzn\.to/|link\.amazon/|temu\.(to|com)/|"
                       r"comic-app|keepitrealnow\.com", re.I)


def database():
    from backend import campaign_api
    db = sqlite3.connect(campaign_api.root() / "comment-replies.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS comments (platform TEXT NOT NULL, id TEXT NOT NULL, at REAL NOT NULL,
        action TEXT NOT NULL, author TEXT, text TEXT, reply TEXT, place TEXT, PRIMARY KEY(platform, id))""")
    db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return db


def setting(db, key, default):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def is_on(db):
    return setting(db, "on", "1") != "0"


# ── Deciding ──────────────────────────────────────────────────────────────────
def product_link(text):
    """The first product link in a video or post's description, or the website."""
    for link in LINK.findall(text or ""):
        link = link.rstrip(".,;:!")
        if GOOD_LINK.search(link):
            return link
    return SITE


def decide(comment, description):
    """('reply', text), ('owner', None) or ('skip', None) for one comment."""
    text = " ".join(str(comment or "").split())
    if not text:
        return "skip", None
    if TOUCHY.search(text) or LINK.search(text):
        return "owner", None
    if BUY.search(text):
        from backend import blog_writer
        link = product_link(description)
        line = blog_writer.disclosure(link)
        answer = "Thanks for asking! You can find it here: " + link
        return "reply", answer + ((" (" + line + ")") if line else "")
    if "?" in text:
        return "owner", None
    if PRAISE.search(text) and len(text.split()) <= 25:
        return "reply", "Thank you so much! Glad it helped. Follow for more tips."
    return "skip", None


def replies_today(db):
    start = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return db.execute("SELECT COUNT(*) FROM comments WHERE action='replied' AND at>=?", (start,)).fetchone()[0]


def handle(db, platform, comment_id, author, text, place, description, can_reply, send):
    """Decide and, if allowed, answer one comment. Records it so it is never handled twice."""
    if db.execute("SELECT 1 FROM comments WHERE platform=? AND id=?", (platform, comment_id)).fetchone():
        return None
    action, answer = decide(text, description)
    if action == "reply" and (not can_reply or replies_today(db) >= MAX_A_DAY):
        action = "owner" if "?" in text or BUY.search(text) else "skip"
        answer = None
    if action == "reply":
        try:
            send(answer)
            action = "replied"
        except Exception:
            log.exception("Comment reply failed on %s", platform)
            action, answer = "owner", None
    db.execute("INSERT INTO comments VALUES (?,?,?,?,?,?,?,?)",
               (platform, comment_id, time.time(), action, (author or "")[:80], (text or "")[:500], answer, place))
    return action


# ── YouTube ───────────────────────────────────────────────────────────────────
def youtube_run(db):
    from backend import youtube_publisher as yt
    for slot in yt.SLOTS:
        try:
            connection = yt.credentials(slot=slot)
        except Exception:
            continue
        channel = connection.get("channel_id")
        if not channel:
            continue
        can_reply = YT_REPLY_SCOPE in str(connection.get("scopes") or "")
        threads = yt.api_get("commentThreads", connection, part="snippet", allThreadsRelatedToChannelId=channel,
                             order="time", maxResults=50, textFormat="plainText").get("items", [])
        descriptions = {}
        for thread in threads:
            top = thread["snippet"]["topLevelComment"]["snippet"]
            published = datetime.datetime.fromisoformat(top["publishedAt"].replace("Z", "+00:00")).timestamp()
            if (time.time() - published > WEEK or thread["snippet"].get("totalReplyCount", 0)
                    or (top.get("authorChannelId") or {}).get("value") == channel or not thread["snippet"].get("canReply", True)):
                continue
            video = thread["snippet"].get("videoId", "")
            if video not in descriptions:
                items = yt.api_get("videos", connection, part="snippet", id=video).get("items", [])
                descriptions[video] = items[0]["snippet"].get("description", "") if items else ""

            def send(answer, parent=thread["id"]):
                yt.data(yt.call("POST", yt.API + "comments", params={"part": "snippet"},
                                headers={"Authorization": "Bearer " + connection["access_token"]},
                                json={"snippet": {"parentId": parent, "textOriginal": answer}}))
            handle(db, "youtube", thread["id"], top.get("authorDisplayName"), top.get("textOriginal") or top.get("textDisplay"),
                   "https://www.youtube.com/watch?v=" + video, descriptions[video], can_reply, send)


# ── Facebook ──────────────────────────────────────────────────────────────────
def facebook_run(db):
    from backend import facebook_publisher as fb
    grant = fb.page()
    if not grant or not FB_REPLY_SCOPES.issubset(set(grant.get("scopes") or [])):
        return            # Reading Page comments also needs the new permission; nothing to do until then.
    data = fb.api("GET", "%s/published_posts" % grant["id"], params={
        "fields": "id,message,permalink_url,comments.limit(25){id,message,from,created_time,comment_count}", "limit": 15})
    for post in data.get("data", []):
        for comment in (post.get("comments") or {}).get("data", []):
            sent = datetime.datetime.strptime(comment["created_time"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
            if time.time() - sent > WEEK or comment.get("comment_count") or (comment.get("from") or {}).get("id") == grant["id"]:
                continue

            def send(answer, target=comment["id"]):
                fb.api("POST", "%s/comments" % target, data={"message": answer})
            handle(db, "facebook", comment["id"], (comment.get("from") or {}).get("name"), comment.get("message"),
                   post.get("permalink_url", ""), post.get("message", ""), True, send)


def tick(now=None):
    """Called every half minute by the Autopilot worker; works every two hours."""
    now = now or time.time()
    with closing(database()) as db, db:
        if not is_on(db) or now - float(setting(db, "last_run", "0")) < EVERY:
            return None
        db.execute("INSERT OR REPLACE INTO settings VALUES ('last_run', ?)", (str(now),))
    for platform, run in (("YouTube", youtube_run), ("Facebook", facebook_run)):
        try:
            with closing(database()) as db, db:
                run(db)
        except Exception:
            log.exception("Comment replies: %s check failed", platform)
    return True


# ── Reports and the switch ───────────────────────────────────────────────────
def summary():
    from backend import youtube_publisher as yt, facebook_publisher as fb
    yt_reply = False
    for slot in yt.SLOTS:
        try:
            yt_reply = yt_reply or YT_REPLY_SCOPE in str(yt.credentials(slot=slot).get("scopes") or "")
        except Exception:
            pass
    grant = fb.page()
    fb_reply = bool(grant and FB_REPLY_SCOPES.issubset(set(grant.get("scopes") or [])))
    since = time.time() - 86400
    with closing(database()) as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM comments WHERE at>=? ORDER BY at DESC", (since,))]
        on = is_on(db)
    return {"on": on, "youtube_can_reply": yt_reply, "facebook_can_reply": fb_reply,
            "replied": [r for r in rows if r["action"] == "replied"],
            "for_owner": [r for r in rows if r["action"] == "owner"]}


def report_lines():
    data = summary()
    lines = ["- Auto-answer: %s. YouTube answering %s, Facebook answering %s" % (
        "ON" if data["on"] else "OFF", "ready" if data["youtube_can_reply"] else "needs reconnect",
        "ready" if data["facebook_can_reply"] else "needs reconnect")]
    lines.append("- Answered by itself in the last day: %d" % len(data["replied"]))
    for row in data["for_owner"][:8]:
        lines.append('- NEEDS YOU (%s) %s: "%s" %s' % (row["platform"], row["author"] or "someone", row["text"][:140], row["place"]))
    return lines


class Switch(BaseModel):
    on: bool


@router.get("/api/v1/comment-replies")
def read(request: Request):
    from backend.photo_video_api import video_guard
    video_guard(request)
    return summary()


@router.post("/api/v1/comment-replies")
def switch(payload: Switch, request: Request):
    from backend.photo_video_api import video_guard
    video_guard(request)
    with closing(database()) as db, db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('on', ?)", ("1" if payload.on else "0",))
    return summary()
