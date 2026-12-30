"""Owner-only scoreboard for the daily tips plan.

It reads what each posted tip video earned, works out which kinds of tip are
doing best, and acts on the safe part by itself: it chooses which tip is made
and posted next. Anything larger is written down as a yes-or-no question for
the owner and nothing happens until he answers. Numbers this server cannot
read for itself, such as affiliate clicks and orders, are saved through the
signals endpoint.
"""
from contextlib import closing
import datetime
import logging
import time
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pathlib import Path
from pydantic import BaseModel, Field

from backend import growth_plan as growth
from backend import photo_video_api as studio

router = APIRouter()
log = logging.getLogger(__name__)
TEST_EVERY = 4          # every fourth pick tries the kind of tip with the fewest videos so far
_refreshed = {"at": 0.0}


def tables(db):
    db.execute("CREATE TABLE IF NOT EXISTS assignments (date TEXT PRIMARY KEY, day INTEGER NOT NULL, reason TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS metrics (day INTEGER PRIMARY KEY, views INTEGER NOT NULL, likes INTEGER NOT NULL, read TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS signals (date TEXT NOT NULL, source TEXT NOT NULL, metric TEXT NOT NULL, value REAL NOT NULL, PRIMARY KEY (date, source, metric))")
    db.execute("CREATE TABLE IF NOT EXISTS decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, made TEXT NOT NULL, text TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS proposals (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT UNIQUE NOT NULL,
        made TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL, answer TEXT, answered TEXT)""")
    return db


def is_on(db):
    row = db.execute("SELECT value FROM settings WHERE key='scoreboard_auto'").fetchone()
    return not row or row[0] != "0"


def posted_days(db):
    try:
        return {row[0] for row in db.execute("SELECT day FROM shorts")}
    except Exception:     # the Shorts table appears with the first automatic post
        return set()


def by_category(db):
    """Average views of the posted tips of each kind: {category: (videos, average views)}."""
    totals = {}
    try:        # a video posted in the last two days has not had time to be seen
        fresh = (datetime.datetime.now() - datetime.timedelta(days=2)).isoformat()
        young = {row[0] for row in db.execute("SELECT day FROM shorts WHERE queued>?", (fresh,))}
    except Exception:
        young = set()
    for row in db.execute("SELECT day, views FROM metrics"):
        if row[0] in young:
            continue
        try:
            category = growth.entry(row[0])["category"]
        except KeyError:
            continue
        count, views = totals.get(category, (0, 0))
        totals[category] = (count + 1, views + row[1])
    return {category: (count, views / count) for category, (count, views) in totals.items()}


def ending_test(db):
    """The kitchen tips that end with the follow line beside those that stop on the last step.

    Only videos posted at least two days ago count, so a new one is not judged on its first hours."""
    push = growth.kitchen_push
    try:
        settled = {row[0] for row in db.execute("SELECT day FROM shorts WHERE queued<?",
                   ((datetime.datetime.now() - datetime.timedelta(days=2)).isoformat(),))}
    except Exception:
        settled = set()
    views = {row[0]: row[1] for row in db.execute("SELECT day, views FROM metrics") if row[0] in settled}
    halves = {}
    for name, plain in (("follow", False), ("none", True)):
        found = [views[day] for day in push.TESTED if day in views and (day in push.NO_ENDING) == plain]
        halves[name] = {"videos": len(found), "average": round(sum(found) / len(found)) if found else 0}
    return halves


def missed(db, date):
    """Push tips whose day has passed without a post. Each gets one more turn, so a bad one cannot block the line."""
    return {row[0] for row in db.execute("SELECT day FROM assignments GROUP BY day HAVING COUNT(*)<2 AND MAX(substr(date,1,10))<?", (date,))
            if row[0] in growth.ready_tips.DAYS + growth.kitchen_push.DAYS}


def ranked(db, taken=(), date=None):
    """Tips still to post, best first, each with the plain reason for its place."""
    tables(db)
    assigned = {row[0] for row in db.execute("SELECT day FROM assignments")}
    if date:
        assigned -= missed(db, date)
    used = posted_days(db) | assigned | set(taken)
    results = by_category(db)
    measured = sum(count for count, _ in results.values())
    overall = sum(count * average for count, average in results.values()) / measured if measured else 0.0
    dropped = {row[0][5:] for row in db.execute("SELECT key FROM proposals WHERE answer='yes' AND key LIKE 'drop-%'")}
    rows = []
    first = {day: place for place, day in enumerate(growth.FIRST)}
    for item in growth.plan() + growth.product_tips() + growth.kitchen_tips() + growth.finished_tips():
        day = item["day"]
        if day in used or day not in growth._STOCK or item["category"] in dropped:
            continue
        if (day in growth.PRODUCT_OF or day in growth.kitchen_push.DAYS or day in growth.ready_tips.DAYS) and day not in first:
            continue        # a product or kitchen push tip is only made while it is on the list of tips to make first
        count, average = results.get(item["category"], (0, overall))
        name = growth.CATEGORIES[item["category"]]
        if day in growth.ready_tips.DAYS:
            reason = "A finished video you asked to put in the rotation. These go out first."
        elif day in growth.kitchen_push.DAYS:
            reason = "Part of the two-week kitchen push. These go out first, two a day."
        elif day in first:
            reason = "A tip that leads to %s, one of your own products. These go out first." % item["product"]
        elif not measured:
            reason = "Next in the plan. No view counts yet."
        elif count:
            reason = "%s average %s views a video so far." % (name, format(round(average), ","))
        else:
            reason = "%s has no videos yet, so it gets a fair first try." % name
        rows.append({"day": day, "topic": item["topic"], "category": item["category"], "category_name": name,
                     "score": average, "tested": count, "reason": reason})
    rows.sort(key=lambda row: (first.get(row["day"], len(first)), -row["score"], row["day"]))
    return rows


def choose(db, picks_so_far, taken=(), date=None):
    rows = ranked(db, taken, date)
    if not rows:
        return None
    if rows[0]["day"] in growth.FIRST:
        return rows[0]
    if picks_so_far and picks_so_far % TEST_EVERY == 0:
        least = min(rows, key=lambda row: (row["tested"], -row["score"], row["day"]))
        if least["tested"] < rows[0]["tested"]:
            return {**least, "reason": "A test: %s has the fewest videos so far." % least["category_name"]}
    return rows[0]


def pick(db, calendar_day, date):
    """The plan day to make and post on ``date``. Remembered, so a day never changes once chosen."""
    tables(db)
    row = db.execute("SELECT day FROM assignments WHERE date=?", (date,)).fetchone()
    if row:
        return row[0]
    first = not db.execute("SELECT 1 FROM assignments").fetchone()
    chosen = None if first or not is_on(db) else choose(db, db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0], date=date)
    if chosen and chosen["day"] != calendar_day:
        day, reason = chosen["day"], chosen["reason"]
        db.execute("INSERT INTO decisions (made, text) VALUES (?,?)",
                   (date, "Chose “%s” as the next video. %s" % (chosen["topic"], reason)))
    else:
        day, reason = (chosen["day"], chosen["reason"]) if chosen else (calendar_day, "Followed the plan's own order.")
    db.execute("INSERT OR IGNORE INTO assignments VALUES (?,?,?)", (date, day, reason))
    return db.execute("SELECT day FROM assignments WHERE date=?", (date,)).fetchone()[0]


def second_pick(db, date):
    """The day's second tip during the two-week push, or None when there is none left."""
    tables(db)
    slot = date + " second"
    row = db.execute("SELECT day FROM assignments WHERE date=?", (slot,)).fetchone()
    if row:
        return row[0]
    chosen = next((row for row in ranked(db, date=date) if row["day"] in growth.ready_tips.DAYS + growth.kitchen_push.DAYS), None)
    if not chosen:
        return None
    db.execute("INSERT INTO assignments VALUES (?,?,?)", (slot, chosen["day"], chosen["reason"]))
    db.execute("INSERT INTO decisions (made, text) VALUES (?,?)",
               (date, "Chose “%s” as today's second video. %s" % (chosen["topic"], chosen["reason"])))
    return chosen["day"]


def queue(db, size=5):
    """The next few tips in the order they would be chosen today. Nothing is saved."""
    count = db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0]
    from backend import growth_api
    date = growth_api.today().isoformat()
    taken, rows = set(), []
    for step in range(size):
        chosen = choose(db, count + step, taken, date)
        if not chosen:
            break
        taken.add(chosen["day"])
        rows.append({key: chosen[key] for key in ("day", "topic", "category_name", "reason")})
    return rows


def propose(db, key, title, detail):
    db.execute("INSERT OR IGNORE INTO proposals (key, made, title, detail) VALUES (?,?,?,?)",
               (key, datetime.date.today().isoformat(), title, detail))


def latest(db, source, metric):
    row = db.execute("SELECT value, date FROM signals WHERE source=? AND metric=? ORDER BY date DESC LIMIT 1",
                     (source, metric)).fetchone()
    return (row[0], row[1]) if row else (None, None)


def questions(db):
    """Write down the changes that are the owner's to decide."""
    clicks, when = latest(db, "amazon", "clicks")
    orders, _ = latest(db, "amazon", "orders")
    if clicks is not None and orders is not None and clicks >= 50 and orders == 0:
        propose(db, "amazon-clicks-no-orders-" + when[:7], "Amazon links get clicks but no orders",
                "%d clicks and 0 orders in the last 30 days. Should the tip videos link to lower-priced products "
                "(under $15), which people buy more easily?" % clicks)
    results = by_category(db)
    if len(results) >= 2 and sum(count for count, _ in results.values()) >= 6:
        worst = min(results, key=lambda category: results[category][1])
        best = max(results, key=lambda category: results[category][1])
        if results[worst][0] >= 2 and results[worst][1] * 4 < results[best][1]:
            propose(db, "drop-" + worst, "Stop making %s videos?" % growth.CATEGORIES[worst].lower(),
                    "They average %d views a video. %s average %d. Should the remaining ones be skipped?"
                    % (results[worst][1], growth.CATEGORIES[best], results[best][1]))


def refresh(force=False):
    """Read each posted tip's views from YouTube into the scoreboard. Never raises."""
    if not force and time.time() - _refreshed["at"] < 900:
        return
    _refreshed["at"] = time.time()
    try:
        from backend import growth_youtube, publishing_api
        found = growth_youtube.connection()
        with closing(growth_youtube.database()) as db, db:
            tables(db)
            ids = {}
            for row in db.execute("SELECT day, video FROM shorts"):
                job = publishing_api.campaign_job(row["video"], "growth")
                if job and job.get("video_id"):
                    ids[job["video_id"]] = row["day"]
            if found and ids:
                live = growth_youtube.numbers(found, list(ids))
                now = datetime.datetime.now().isoformat(timespec="seconds")
                for video, counts in live["videos"].items():
                    db.execute("INSERT OR REPLACE INTO metrics VALUES (?,?,?,?)",
                               (ids[video], counts["views"], counts["likes"], now))
                if live["subscribers"] is not None:
                    db.execute("INSERT OR REPLACE INTO signals VALUES (?,?,?,?)",
                               (datetime.date.today().isoformat(), "youtube", "subscribers", live["subscribers"]))
            questions(db)
    except Exception:
        log.exception("Scoreboard refresh failed")


def overview(db):
    tables(db)
    results = by_category(db)
    videos = [{"day": row["day"], "topic": growth.entry(row["day"])["topic"], "views": row["views"], "likes": row["likes"]}
              for row in db.execute("SELECT * FROM metrics ORDER BY views DESC")]
    signals = [dict(row) for row in db.execute(
        "SELECT source, metric, value, MAX(date) AS date FROM signals GROUP BY source, metric ORDER BY source, metric")]
    return {
        "auto": is_on(db),
        "views": sum(video["views"] for video in videos),
        "videos": videos,
        "categories": sorted(({"name": growth.CATEGORIES[key], "videos": count, "average": round(average)}
                              for key, (count, average) in results.items()), key=lambda row: -row["average"]),
        "queue": queue(db),
        "ending_test": ending_test(db),
        "decisions": [dict(row) for row in db.execute("SELECT made, text FROM decisions ORDER BY id DESC LIMIT 15")],
        "questions": [dict(row) for row in db.execute(
            # An agent asks the same thing again each week until it is answered. Only its newest wording is shown.
            "SELECT id, made, title, detail FROM proposals p WHERE answer IS NULL AND NOT (key LIKE 'agent-%' AND EXISTS "
            "(SELECT 1 FROM proposals n WHERE n.answer IS NULL AND n.key LIKE 'agent-%' AND n.title=p.title AND n.id>p.id)) ORDER BY id")],
        "answered": [dict(row) for row in db.execute(
            "SELECT title, answer, answered FROM proposals WHERE answer IS NOT NULL ORDER BY id DESC LIMIT 10")],
        "signals": signals,
        "agent": agent_summary(),
        "pinterest": pinterest_summary(),
    }


def agent_summary():
    try:
        from backend import ad_agent
        return ad_agent.summary()
    except Exception:
        log.exception("Advertising agent summary unavailable")
        return {"note": None, "made": None, "openings": []}


def pinterest_summary():
    try:
        from backend import pinterest_agent
        return pinterest_agent.summary()
    except Exception:
        log.exception("Pinterest agent summary unavailable")
        return {"on": False, "pins_this_week": 0, "note": None, "made": None, "recent": []}


def report_lines():
    """A few plain lines for the daily email."""
    from backend import growth_youtube
    with closing(growth_youtube.database()) as db, db:
        data = overview(db)
    lines = ["- %s: %s views a video (%d made)" % (row["name"], format(row["average"], ","), row["videos"])
             for row in data["categories"]]
    test = data["ending_test"]
    if test["follow"]["videos"] and test["none"]["videos"]:
        lines.append("- Kitchen tip endings: %s views a video with the follow line (%d made), %s without it (%d made)" % (
            format(test["follow"]["average"], ","), test["follow"]["videos"],
            format(test["none"]["average"], ","), test["none"]["videos"]))
    lines += ["- Next up: " + row["topic"] for row in data["queue"][:3]]
    lines += ["- NEEDS YOUR YES OR NO: " + row["title"] for row in data["questions"]]
    return lines


class Auto(BaseModel):
    auto: bool


class Signal(BaseModel):
    source: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")
    metric: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")
    value: float = Field(ge=0, le=1e9)
    date: Optional[datetime.date] = None


class Question(BaseModel):
    key: str = Field(min_length=3, max_length=80, pattern=r"^[a-z0-9_-]+$")
    title: str = Field(min_length=3, max_length=120)
    detail: str = Field(min_length=3, max_length=600)


class Answer(BaseModel):
    answer: str = Field(pattern=r"^(yes|no)$")


@router.get("/scoreboard")
def page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "scoreboard.html",
                        headers={"Cache-Control": "no-store"})


@router.get("/api/v1/scoreboard")
def read(request: Request):
    studio.video_guard(request)
    refresh()
    from backend import growth_youtube
    with closing(growth_youtube.database()) as db, db:
        return overview(db)


@router.get("/api/v1/scoreboard/today")
def today(request: Request):
    studio.video_guard(request)
    from backend import today as screen
    return screen.summary()


@router.post("/api/v1/scoreboard/settings")
def save(payload: Auto, request: Request):
    studio.video_guard(request)
    from backend import growth_youtube
    with closing(growth_youtube.database()) as db, db:
        tables(db)
        db.execute("INSERT OR REPLACE INTO settings VALUES ('scoreboard_auto',?)", ("1" if payload.auto else "0",))
        db.execute("INSERT INTO decisions (made, text) VALUES (?,?)", (datetime.date.today().isoformat(),
                   "You turned automatic topic choice %s." % ("on" if payload.auto else "off")))
        return overview(db)


@router.post("/api/v1/scoreboard/signals")
def record(payload: Signal, request: Request):
    studio.video_guard(request)
    from backend import growth_youtube
    with closing(growth_youtube.database()) as db, db:
        tables(db)
        db.execute("INSERT OR REPLACE INTO signals VALUES (?,?,?,?)",
                   ((payload.date or datetime.date.today()).isoformat(), payload.source, payload.metric, payload.value))
        questions(db)
        return overview(db)


@router.post("/api/v1/scoreboard/questions")
def ask(payload: Question, request: Request):
    studio.video_guard(request)
    from backend import growth_youtube
    with closing(growth_youtube.database()) as db, db:
        tables(db)
        propose(db, payload.key, payload.title, payload.detail)
        return overview(db)


@router.post("/api/v1/scoreboard/questions/{question}")
def answer(question: int, payload: Answer, request: Request):
    studio.video_guard(request)
    from backend import growth_youtube
    with closing(growth_youtube.database()) as db, db:
        tables(db)
        row = db.execute("SELECT key, title FROM proposals WHERE id=? AND answer IS NULL", (question,)).fetchone()
        if not row:
            raise HTTPException(404, "That question is already answered.")
        today = datetime.date.today().isoformat()
        db.execute("UPDATE proposals SET answer=?, answered=? WHERE id=?", (payload.answer, today, question))
        if row["key"].startswith("agent-"):         # one answer settles the earlier weeks' copies of the same question
            db.execute("UPDATE proposals SET answer=?, answered=? WHERE answer IS NULL AND key LIKE 'agent-%' AND title=? AND id<?",
                       (payload.answer, today, row["title"], question))
        db.execute("INSERT INTO decisions (made, text) VALUES (?,?)",
                   (today, "You answered %s to: %s" % (payload.answer.upper(), row["title"])))
    if row["key"].startswith("agent-"):
        from backend import ad_agent
        ad_agent.on_answer(row["key"], payload.answer)
    if row["key"].startswith("guide-"):
        from backend import auto_guide
        auto_guide.on_answer(row["key"], payload.answer)
    if row["key"].startswith("pinagent-"):
        from backend import pinterest_agent
        pinterest_agent.on_answer(row["key"], payload.answer)
    with closing(growth_youtube.database()) as db, db:
        return overview(db)
