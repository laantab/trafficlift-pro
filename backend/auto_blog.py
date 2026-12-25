"""Daily auto-blog for keepitrealnow.com (owner's go-ahead, 19 Dec 2026).

Once a day, after RUN_AT Pacific time, it takes the next post in the Blog Writer's
plan, finds two pictures for it, has the Blog Assistant research and write the
draft, and publishes it only when the draft passes every one of the owner's blog
standards and quality checks. Anything less stays on the Blog Writer page for
the owner, with the reason in the daily email.

Safety rules, the same as the hand-made path:
- one attempt a day, recorded before any paid call, so a restart never repeats it;
- a topic that ever failed is not tried again by itself (the owner can still do it by hand);
- health, money and legal topics are skipped;
- paid calls go through the pilot allowance; it stops before the writing allowance
  runs out, keeping KEEP_CENTS for PDF guides;
- pictures come from the site's own media library, or free Pexels photos added to
  that library through the TrafficLift website plugin (version 1.2.0 or later).
"""
from contextlib import closing
import datetime
import logging
import json
import re
import uuid
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from backend import blog_writer as blog

log = logging.getLogger(__name__)
router = APIRouter()
ZONE = ZoneInfo("America/Los_Angeles")
RUN_AT = (6, 15)          # 6:15 AM Pacific
LAST_HOUR = 21            # after 9 PM a missed day is skipped, not run late
KEEP_CENTS = 500          # writing allowance left for PDF guides


def database():
    db = blog.database()
    db.execute("""CREATE TABLE IF NOT EXISTS auto_blog_days (day TEXT PRIMARY KEY, n INTEGER, state TEXT NOT NULL,
        note TEXT NOT NULL, url TEXT, at TEXT NOT NULL)""")
    db.execute("CREATE TABLE IF NOT EXISTS auto_blog_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return db


def is_on(db):
    row = db.execute("SELECT value FROM auto_blog_settings WHERE key='on'").fetchone()
    return (row["value"] if row else "1") != "0"


def now_here():
    return datetime.datetime.now(ZONE)


# ── Topic ─────────────────────────────────────────────────────────────────────
def tried():
    """Posts the Blog Assistant should not start again: one with a usable attempt, or two stopped ones."""
    from backend import blog_assistant
    with closing(blog_assistant.database()) as db:
        return {row[0] for row in db.execute(
            "SELECT n FROM drafts GROUP BY n HAVING SUM(state!='needs_attention')>0 OR COUNT(*)>=?",
            (blog_assistant.MAX_TRIES,))}


def next_topic(db):
    from backend import blog_assistant
    skip = tried()
    # A topic the owner added himself today goes first (time-limited pushes like Christmas); then list order.
    today = now_here().date().isoformat()
    rows = list(db.execute("SELECT * FROM blog_posts WHERE status='to write' ORDER BY n"))
    rows.sort(key=lambda row: 0 if str(row["updated"] or "") == "owner " + today else 1)
    for row in rows:
        if row["n"] not in skip and not blog_assistant.BLOCKED.search(row["question"]):
            return dict(row)
    return None


def topics_left(db):
    from backend import blog_assistant
    skip = tried()
    return sum(1 for row in db.execute("SELECT n, question FROM blog_posts WHERE status='to write'")
               if row["n"] not in skip and not blog_assistant.BLOCKED.search(row["question"]))


# ── Pictures ──────────────────────────────────────────────────────────────────
def library(question):
    """[(media id, alt)] from the site's own library that share the topic's words, best first."""
    words = blog.key_words(question)
    found = {}
    for word in sorted(words, key=len, reverse=True)[:4]:
        try:
            reply = blog.requests.get(blog.SITE + "/wp-json/wp/v2/media",
                                      params={"search": word, "per_page": 20, "media_type": "image",
                                              "_fields": "id,alt_text,source_url"},
                                      timeout=10, allow_redirects=False)
            rows = reply.json() if reply.status_code == 200 else []
        except (blog.requests.RequestException, ValueError):
            rows = []
        for row in rows if isinstance(rows, list) else []:
            alt = str(row.get("alt_text") or "")
            url = str(row.get("source_url") or "")
            if len(alt) >= 10 and url.startswith(blog.SITE + "/wp-content/uploads/") and not re.search(r"\b(pin|cover)\b", alt, re.I):
                score = len(words & blog.key_words(alt))
                if score:
                    found[int(row["id"])] = (score, alt)
    return [(media, alt) for media, (score, alt) in sorted(found.items(), key=lambda item: -item[1][0])]


def pexels(question, count):
    """[(photo address, description, photographer)] of free landscape Pexels photos for the topic."""
    from backend import stock_media
    key = stock_media.keys()["pexels"]
    if not key:
        return []
    query = " ".join(sorted(blog.key_words(question), key=len, reverse=True)[:3])
    try:
        data = stock_media.get("https://api.pexels.com/v1/search", headers={"Authorization": key},
                               params={"query": query, "orientation": "landscape", "per_page": 15}).json()
    except Exception:
        return []
    found = []
    for photo in data.get("photos") or []:
        url = (photo.get("src") or {}).get("large")
        alt = str(photo.get("alt") or "").strip()
        if url and len(alt) >= 10:
            found.append((url, alt[:200], str(photo.get("photographer") or "")))
        if len(found) == count:
            break
    return found


def add_to_library(url, alt, credit):
    """Copy one free photo into the site's media library through the TrafficLift plugin. Its media id, or None."""
    key = blog.website_key()
    try:
        reply = blog.requests.post(blog.SITE + "/wp-json/trafficlift/v1/media", headers={"X-TrafficLift-Key": key},
                                   json={"url": url, "alt": alt, "credit": credit}, timeout=60, allow_redirects=False)
        return int(reply.json()["id"]) if reply.status_code == 201 else None
    except (blog.requests.RequestException, ValueError, KeyError, TypeError):
        return None


def pictures(question):
    """Two different media ids for the post, or None."""
    chosen = [media for media, _ in library(question)][:2]
    if len(chosen) < 2:
        for url, alt, credit in pexels(question, 4):
            media = add_to_library(url, alt, credit)
            if media and media not in chosen:
                chosen.append(media)
            if len(chosen) == 2:
                break
    return chosen if len(chosen) == 2 else None


# ── The daily run ─────────────────────────────────────────────────────────────
def allowance_ok():
    from backend import pilot_budget as budget
    data = budget.snapshot()
    if not data["enabled"]:
        return "the pilot spending controls are off or the pilot has ended (turn them on in PDF Ideas)"
    used = sum(r["cents"] for r in data["reservations"]
               if r["period"] == data["current_period"] and r["category"] == "writing")
    if used + 100 > budget.LIMITS["writing"] - KEEP_CENTS:
        return "this month's writing allowance is nearly used; the rest is kept for PDF guides"
    return None


def record(day, state, note, n=None, url=None):
    with closing(database()) as db, db:
        db.execute("INSERT OR REPLACE INTO auto_blog_days VALUES (?,?,?,?,?,?)",
                   (day, n, state, note, url, now_here().isoformat(timespec="minutes")))


def run(day):
    """One day's post. Returns the state it ended in."""
    from backend import blog_assistant, pdf_ideas
    if not blog.website_key():
        record(day, "waiting", "The website connection needs setup.")
        return "waiting"
    if not pdf_ideas.writer_key() or not pdf_ideas.search_key():
        record(day, "waiting", "The writing or research key is missing.")
        return "waiting"
    problem = allowance_ok()
    if problem:
        record(day, "waiting", "No post today: " + problem + ".")
        return "waiting"
    try:
        from backend import topic_finder
        topic_finder.refill()
    except Exception:
        log.exception("Topic finder failed")
    with closing(database()) as db:
        topic = next_topic(db)
    if not topic:
        record(day, "waiting", "No topics left, and the topic finder found no new questions today.")
        return "waiting"
    n = topic["n"]
    record(day, "working", "Writing: " + topic["title"], n)       # before any paid call: never repeated
    media = pictures(topic["question"])
    if not media:
        record(day, "needs you", "Could not find two pictures for: %s. Nothing was paid for." % topic["title"], n)
        return "needs you"
    try:
        job = blog_assistant.prepare_job(n, media[0], media[1], str(uuid.uuid4()))
    except HTTPException as stop:
        record(day, "needs you", "%s: %s" % (topic["title"], stop.detail), n)
        return "needs you"
    quality = job.get("quality") or {}
    if job.get("state") != "review" or not quality.get("passed_structure_checks") or quality.get("local_overlap"):
        why = job.get("message") or "; ".join(quality.get("missing") or []) or "the draft did not pass its checks"
        if job.get("state") == "review" and not quality.get("local_overlap"):
            job["state"] = "needs_attention"    # a weak draft: let the topic be written once more
            blog_assistant.save_job(job)
        message = "Draft saved for your review, not published" if job.get("draft") else "Stopped before a complete draft, not published"
        record(day, "needs you", "%s (%s): %s" % (message, why, topic["title"]), n)
        return "needs you"
    try:
        blog_assistant.accept_job(n, job["id"])
        data = blog.publish_post(n)
    except HTTPException as stop:
        record(day, "needs you", "Written but not published (%s): %s" % (stop.detail, topic["title"]), n)
        return "needs you"
    url = next((row["url"] for row in data["posts"] if row["n"] == n), None)
    record(day, "published", "Published: " + topic["title"], n, url)
    log.warning("AUTOBLOG published post %s", n)
    return "published"


def tick(now=None):
    """Called every half minute by the Autopilot worker."""
    now = now or now_here()
    start = now.replace(hour=RUN_AT[0], minute=RUN_AT[1], second=0, microsecond=0)
    if not start <= now < now.replace(hour=LAST_HOUR, minute=0, second=0, microsecond=0):
        return None
    day = now.date().isoformat()
    with closing(database()) as db:
        if not is_on(db) or db.execute("SELECT 1 FROM auto_blog_days WHERE day=?", (day,)).fetchone():
            return None
    try:
        return run(day)
    except Exception:
        log.exception("Auto-blog failed")
        record(day, "needs you", "Something went wrong. Nothing more will be tried today.")
        return "needs you"


# ── Reports and the switch ───────────────────────────────────────────────────
def summary():
    with closing(database()) as db:
        days = [dict(row) for row in db.execute("SELECT * FROM auto_blog_days ORDER BY day DESC LIMIT 14")]
        return {"on": is_on(db), "runs_at": "%d:%02d AM Pacific" % RUN_AT, "topics_left": topics_left(db), "days": days}


def report_lines():
    data = summary()
    lines = ["- Daily auto-blog: %s, %d topic(s) left" % ("ON" if data["on"] else "OFF", data["topics_left"])]
    if data["days"]:
        last = data["days"][0]
        lines.append("- Auto-blog %s: %s%s" % (last["day"], last["note"], (" " + last["url"]) if last.get("url") else ""))
    with closing(database()) as db:
        new = [r["question"] for r in db.execute(
            "SELECT question FROM blog_posts WHERE updated=? ORDER BY n",
            ("added by topic finder " + datetime.date.today().isoformat(),))]
    lines += ["- NEW TOPIC found today: " + q for q in new]
    return lines


class Switch(BaseModel):
    on: bool


@router.get("/api/v1/auto-blog")
def read(request: Request):
    blog.studio.video_guard(request)
    return summary()


@router.post("/api/v1/auto-blog")
def switch(payload: Switch, request: Request):
    blog.studio.video_guard(request)
    with closing(database()) as db, db:
        db.execute("INSERT OR REPLACE INTO auto_blog_settings VALUES ('on', ?)", ("1" if payload.on else "0",))
    return summary()


@router.post("/api/v1/auto-blog/try-again")
def try_again(request: Request):
    """After a stopped day, write one more post today (once per day). Runs in the background."""
    blog.studio.video_guard(request)
    day = now_here().date().isoformat()
    with closing(database()) as db, db:
        row = db.execute("SELECT state FROM auto_blog_days WHERE day=?", (day,)).fetchone()
        if not row or row[0] != "needs you":
            raise HTTPException(409, "Today's post did not stop, so there is nothing to try again.")
        used = db.execute("SELECT value FROM auto_blog_settings WHERE key=?", ("retried " + day,)).fetchone()
        if used and int(used[0]) >= 2:
            raise HTTPException(409, "Today's post was already tried again twice.")
        db.execute("INSERT OR REPLACE INTO auto_blog_settings VALUES (?, ?)", ("retried " + day, str(int(used[0]) + 1 if used else 1)))
        stopped_n = db.execute("SELECT n FROM auto_blog_days WHERE day=?", (day,)).fetchone()[0]
        db.execute("DELETE FROM auto_blog_days WHERE day=?", (day,))
    # Today's weak draft (never published) may be written again.
    from backend import blog_assistant
    if stopped_n:
        with closing(blog_assistant.database()) as adb:
            rows = [json.loads(r[0]) for r in adb.execute("SELECT payload FROM drafts WHERE n=? AND state='review'", (stopped_n,))]
        for job in rows:
            if not (job.get("quality") or {}).get("local_overlap"):
                job["state"] = "needs_attention"
                blog_assistant.save_job(job)
    import threading
    threading.Thread(target=tick, daemon=True).start()
    return {"started": True}
