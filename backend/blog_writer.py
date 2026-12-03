"""Owner-only Blog Writer for keepitrealnow.com.

Keeps the list of blog posts to write: each one answers a question people
search for and points to one of the owner's books or products. This server has
no AI writer of its own, so a finished draft is saved through the draft
endpoint. The owner reads it here and one button puts it on the website,
through the TrafficLift plugin on the site and the same website key the daily
visitor totals use.
"""
from contextlib import closing
import datetime
import os
import re
from pathlib import Path
from typing import Optional

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend import growth_api
from backend import photo_video_api as studio

router = APIRouter()
SITE = "https://keepitrealnow.com"
BOOK = SITE + "/partnering-with-schools-in-the-digital-age/"
JUNIOR = "https://payhip.com/b/ESYhW"
AMAZON_LINE = "As an Amazon Associate, I earn from qualifying purchases."
TEMU_LINE = "This post has a Temu affiliate link. We may earn a commission if you buy through it, at no extra cost to you."

# (question people search, post title, what it points to, link)
PLAN = [
    ("How do I tell the school about group chat bullying?",
     "How to Tell the School Your Child Is Being Bullied in a Group Chat (With an Email You Can Copy)",
     "Partnering with Schools in the Digital Age, free sheet", BOOK),
    ("How do I make a family screen time agreement?", "A Family Screen Time Agreement You Can Write in 20 Minutes",
     "Guiding Connected Kids", "https://payhip.com/b/JZYSr"),
    ("How much should a kid charge at a lemonade stand?",
     "How Much Should a Kid Charge for Lemonade? A Simple Profit Lesson", "The Junior CEO Launch Kit", JUNIOR),
    ("What do I get a grandchild who has everything?",
     "Gifts for a Grandchild Who Has Everything: Ideas They Will Keep", "Comic Book Creator",
     "https://comic-app-9dih.onrender.com/"),
    ("How do I organize a small closet with no shelves?", "How to Organize a Small Closet When You Have No Shelves",
     "Small-Space Home Organization for Beginners", "https://www.amazon.com/dp/B0HPWJTY5C?tag=keepitreal039-20"),
    ("How do I freeze broth in freezer bags?", "How to Freeze Broth Flat in Freezer Bags",
     "Freezer bags on Amazon", "https://link.amazon/B02zYnAbH"),
    ("Is a handheld vacuum sealer worth it?",
     "Is a Handheld Vacuum Sealer Worth It? What It Does Well and What It Does Not",
     "Handheld sealer on Amazon", "https://link.amazon/B00xkZkHo"),
    ("Should a second grader have a phone?", "Should a Second Grader Have a Phone? Questions to Ask Before You Decide",
     "Partnering with Schools in the Digital Age", BOOK),
    ("What business can a kid start?", "10 Business Ideas Kids Can Start at Home", "The Junior CEO Launch Kit", JUNIOR),
    ("What should I ask my doctor before fasting?", "Starting Intermittent Fasting: Questions to Ask Your Doctor First",
     "The Fasting Blueprint", "https://www.amazon.com/dp/B0HSXSDDPH?tag=keepitreal039-20"),
    ("What should parents ask about a school phone policy?", "Your School's Phone Policy: 8 Questions Parents Should Ask",
     "Partnering with Schools in the Digital Age", BOOK),
    ("Do heated lunch boxes really work?", "Do Heated Lunch Boxes Really Work? What to Know Before You Buy",
     "3-in-1 Portable Heated Lunch Box", "https://temu.to/k/pr6evov62dm"),
]
ALREADY_LIVE = {1: SITE + "/tell-school-child-bullied-group-chat/"}


def database():
    db = growth_api.database()
    db.execute("""CREATE TABLE IF NOT EXISTS blog_posts (n INTEGER PRIMARY KEY, question TEXT NOT NULL, title TEXT NOT NULL,
        product TEXT NOT NULL, link TEXT NOT NULL, status TEXT NOT NULL, slug TEXT, description TEXT, body TEXT,
        image INTEGER, url TEXT, updated TEXT)""")
    if not db.execute("SELECT 1 FROM blog_posts").fetchone():
        for n, (question, title, product, link) in enumerate(PLAN, 1):
            db.execute("INSERT INTO blog_posts (n, question, title, product, link, status, url) VALUES (?,?,?,?,?,?,?)",
                       (n, question, title, product, link, "published" if n in ALREADY_LIVE else "to write",
                        ALREADY_LIVE.get(n)))
    return db


def disclosure(link):
    """The line the law and the affiliate programs want beside a paid link, or None."""
    host = re.sub(r"^https?://(www\.)?", "", link.lower()).split("/")[0]
    if "amazon" in host or host == "amzn.to":
        return AMAZON_LINE
    if host.startswith("temu."):
        return TEMU_LINE
    return None


def website_key():
    return os.getenv("TRAFFICLIFT_WEBSITE_KEY", "").strip()


def overview(db):
    rows = [dict(row) for row in db.execute(
        "SELECT n, question, title, product, link, status, url, updated FROM blog_posts ORDER BY n")]
    return {"posts": rows, "connected": bool(website_key()),
            "counts": {status: sum(1 for row in rows if row["status"] == status)
                       for status in ("published", "ready", "to write")}}


def find(db, n):
    row = db.execute("SELECT * FROM blog_posts WHERE n=?", (n,)).fetchone()
    if not row:
        raise HTTPException(404, "That post is not in the plan.")
    return row


def report_lines():
    """A few plain lines for the daily email."""
    with closing(database()) as db, db:
        data = overview(db)
    lines = ["- %d on the site, %d ready for your OK, %d still to write"
             % tuple(data["counts"][key] for key in ("published", "ready", "to write"))]
    lines += ["- READY TO PUBLISH: " + row["title"] for row in data["posts"] if row["status"] == "ready"]
    return lines


class Draft(BaseModel):
    title: str = Field(min_length=10, max_length=120)
    slug: str = Field(min_length=3, max_length=80, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    description: str = Field(min_length=50, max_length=160)
    body: str = Field(min_length=600, max_length=40000)
    image: Optional[int] = Field(default=None, ge=1)


class Topic(BaseModel):
    question: str = Field(min_length=10, max_length=160)
    title: str = Field(min_length=10, max_length=120)
    product: str = Field(min_length=3, max_length=120)
    link: str = Field(min_length=12, max_length=300, pattern=r"^https://[^\s<>\"']+$")


@router.get("/blog")
def page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "blog.html",
                        headers={"Cache-Control": "no-store"})


@router.get("/api/v1/blog")
def read(request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        return overview(db)


@router.get("/api/v1/blog/{n}")
def read_one(n: int, request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        return dict(find(db, n))


@router.post("/api/v1/blog/topics")
def add_topic(payload: Topic, request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        db.execute("INSERT INTO blog_posts (n, question, title, product, link, status) "
                   "SELECT COALESCE(MAX(n),0)+1,?,?,?,?,'to write' FROM blog_posts",
                   (payload.question, payload.title, payload.product, payload.link))
        return overview(db)


@router.post("/api/v1/blog/{n}/draft")
def save_draft(n: int, payload: Draft, request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        row = find(db, n)
        if row["status"] == "published":
            raise HTTPException(409, "That post is already on the website. Change it there.")
        if re.search(r"<\s*(script|iframe|style|object|embed|form)\b|\son\w+\s*=|javascript:", payload.body, re.I):
            raise HTTPException(422, "The post can hold only plain writing, headings, lists and links.")
        if row["link"] not in payload.body:
            raise HTTPException(422, "The post must link to %s." % row["product"])
        line = disclosure(row["link"])
        if line and line not in payload.body:
            raise HTTPException(422, "The post needs this line beside its link: " + line)
        db.execute("UPDATE blog_posts SET title=?, slug=?, description=?, body=?, image=?, status='ready', updated=? WHERE n=?",
                   (payload.title, payload.slug, payload.description, payload.body, payload.image,
                    datetime.date.today().isoformat(), n))
        return overview(db)


@router.post("/api/v1/blog/{n}/publish")
def publish(n: int, request: Request):
    studio.video_guard(request)
    key = website_key()
    if not key:
        raise HTTPException(503, "The website connection needs setup before TrafficLift can publish.")
    with closing(database()) as db, db:
        row = find(db, n)
        if row["status"] != "ready":
            raise HTTPException(409, "That post is already on the website." if row["status"] == "published"
                                else "That post is not written yet.")
        try:
            response = requests.post(SITE + "/wp-json/trafficlift/v1/posts", headers={"X-TrafficLift-Key": key}, json={
                "title": row["title"], "slug": row["slug"], "description": row["description"],
                "content": row["body"], "image": row["image"]}, timeout=30, allow_redirects=False)
            data = response.json() if response.status_code in (200, 201, 409) else {}
        except (requests.RequestException, ValueError):
            raise HTTPException(502, "The website did not answer. Nothing was published. Try again in a minute.")
        if response.status_code == 404:
            raise HTTPException(502, "The website is missing the TrafficLift publishing update. Nothing was published.")
        if response.status_code == 409:
            raise HTTPException(409, "The website already has a post at that address. Nothing was published.")
        url = str(data.get("link") or "")
        if response.status_code not in (200, 201) or not url.startswith(SITE + "/"):
            raise HTTPException(502, "The website refused the post. Nothing was published.")
        db.execute("UPDATE blog_posts SET status='published', url=?, updated=? WHERE n=?",
                   (url, datetime.date.today().isoformat(), n))
        return overview(db)
