"""Owner-only Blog Writer for keepitrealnow.com.

Keeps the list of blog posts to write: each one answers a question people
search for and points to one of the owner's books or products. This server has
no AI writer of its own, so a finished draft is saved through the draft
endpoint. The owner reads it here and one button puts it on the website,
through the TrafficLift plugin on the site and the same website key the daily
visitor totals use. The daily auto-blog (backend/auto_blog.py, owner's go-ahead
19 Dec 2026) uses the same checks and the same publishing step once a day.

Every draft has to meet the owner's blog standards (set 6 Dec 2026) before it
is saved as ready: a headline that names the problem, the words people search
for in the title and a heading, short paragraphs, subheadings, a list, bold
key points, a main picture and at least one more inside the post (from the
site's own media library, with a description), a link to another page on the site, an invitation to
get the free email updates, and a closing paragraph that gives the reader
somewhere to go. A draft that misses any of them is refused with the list.

The same check covers search basics: a title short enough to show whole in
search results, a search description of 120 to 160 characters that carries the
search words, a short web address with those words, the words again in the
opening paragraph, at least 500 words, a description on every picture, link
text that says where it goes, and no second main heading.
"""
from contextlib import closing
import datetime
from zoneinfo import ZoneInfo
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
SIGNUP = SITE + "/#free-email-updates"      # the front page's signup section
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


FILLER = set("a an and are be can do does for from get how i in is it my of on or really should that the this to what "
             "when where which who why will with would you your".split())


def key_words(text):
    """The words that carry a phrase's meaning, endings trimmed so 'reading' matches 'read'."""
    def trim(word):
        return next((word[:-len(end)] for end in ("ing", "ed", "es", "s") if word.endswith(end) and len(word) - len(end) >= 3), word)
    return {trim(word) for word in re.findall(r"[a-z']{3,}|\d+", text.lower()) if word not in FILLER}


def standards(payload, row):
    """What the owner's blog standards still find missing in a draft, each in plain words."""
    body, missing = payload.body, []
    strip = lambda html: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()
    paragraphs = [strip(text) for text in re.findall(r"<p\b[^>]*>(.*?)</p>", body, re.S | re.I)]
    headings = [strip(text) for text in re.findall(r"<h[23]\b[^>]*>(.*?)</h[23]>", body, re.S | re.I)]
    links = re.findall(r'<a\b[^>]*\bhref="([^"]+)"', body, re.I)
    search = key_words(row["question"])
    enough = lambda text: len(search & key_words(text)) * 2 >= len(search)
    long = sum(1 for text in paragraphs if len(re.findall(r"[.?!](?=\s|$)", text)) > 4)
    if not (re.search(r"\d", payload.title) or re.match(r"(how|why|what|when|which|should|is|are|do|does|can)\b", payload.title, re.I)):
        missing.append("a headline with a number or a how, why or what promise")
    if not enough(payload.title):
        missing.append("the words people search for in the title (%s)" % row["question"])
    if not any(enough(text) for text in headings):
        missing.append("the words people search for in at least one subheading")
    if len(headings) < 3:
        missing.append("at least three subheadings")
    if long:
        missing.append("short paragraphs (%d run longer than four sentences)" % long)
    if not re.search(r"<(ul|ol)\b", body, re.I):
        missing.append("a bulleted or numbered list")
    if not re.search(r"<(strong|b)\b", body, re.I):
        missing.append("bold text on a key point")
    words_in = len(strip(body).split())
    pictures = re.findall(r"<img\b[^>]*>", body, re.I)
    described = [(re.search(r'\balt="([^"]*)"', tag) or [None, ""])[1] for tag in pictures]
    vague = [text for text in (strip(link).lower() for link in re.findall(r"<a\b[^>]*>(.*?)</a>", body, re.S | re.I))
             if text in ("click here", "here", "this", "link", "read more", "this link")]
    if len(payload.title) > 65:
        missing.append("a title of 65 characters or fewer, so search results show all of it (this one is %d)" % len(payload.title))
    if not 120 <= len(payload.description) <= 160:
        missing.append("a search description of 120 to 160 characters (this one is %d)" % len(payload.description))
    if not enough(payload.description):
        missing.append("the words people search for in the search description")
    if len(payload.slug) > 60 or not enough(payload.slug.replace("-", " ")):
        missing.append("a short web address (60 characters or fewer) that carries the words people search for")
    if not paragraphs or not enough(paragraphs[0]):
        missing.append("the words people search for in the opening paragraph")
    if words_in < 500:
        missing.append("at least 500 words (this one has %d)" % words_in)
    if re.search(r"<h1\b", body, re.I):
        missing.append("no second main heading (use subheadings inside the post; the title is the main heading)")
    if any(len(text.strip()) < 10 for text in described):
        missing.append("a description on every picture")
    if pictures and not any(enough(text) for text in described):
        missing.append("the words people search for in at least one picture's description")
    if vague:
        missing.append("link text that says where the link goes, not '%s'" % vague[0])
    if not payload.image:
        missing.append("a picture")
    inside = re.findall(r"<img\b[^>]*>", body, re.I)
    if not any(re.search(r'\bsrc="%s/wp-content/uploads/[^"]+"' % re.escape(SITE), tag) and re.search(r'\balt="[^"]{10,}"', tag)
               for tag in inside):
        missing.append("a picture inside the post, from your website's own media library, with a description of what it shows")
    if not any(link.startswith(SITE + "/") and link not in (SIGNUP, row["link"]) for link in links):
        missing.append("a link to another article or page on keepitrealnow.com")
    if SIGNUP not in links:
        missing.append("an invitation to get the free email updates, linked to " + SIGNUP)
    if not paragraphs or "<a " not in (re.findall(r"<p\b[^>]*>(.*?)</p>", body, re.S | re.I) or [""])[-1].lower():
        missing.append("a closing paragraph with a link, so the reader is not left at a dead end")
    return missing


def fit_pictures(body):
    """Keep every picture inside the page: no picture may be wider than the column of writing."""
    return re.sub(r"<img\b(?![^>]*\bstyle=)", '<img style="max-width:100%;height:auto;border-radius:8px"', body, flags=re.I)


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
    try:
        from backend import auto_blog
        lines += auto_blog.report_lines()
    except Exception:
        pass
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
        post = dict(find(db, n))
    post["image_url"] = picture_address(post.get("image"))
    return post


def picture_address(image):
    """Where the post's main picture lives on the website, so the preview can show it. None when it cannot be found."""
    if not image:
        return None
    try:
        reply = requests.get("%s/wp-json/wp/v2/media/%d" % (SITE, int(image)), timeout=8, allow_redirects=False)
        address = str(reply.json().get("source_url") or "") if reply.status_code == 200 else ""
    except (requests.RequestException, ValueError, AttributeError):
        return None
    return address if address.startswith(SITE + "/wp-content/uploads/") else None


@router.post("/api/v1/blog/topics")
def add_topic(payload: Topic, request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        db.execute("INSERT INTO blog_posts (n, question, title, product, link, status, updated) "
                   "SELECT COALESCE(MAX(n),0)+1,?,?,?,?,'to write',? FROM blog_posts",
                   (payload.question, payload.title, payload.product, payload.link,
                    "owner " + datetime.datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()))
        return overview(db)


@router.post("/api/v1/blog/{n}/draft")
def save_draft(n: int, payload: Draft, request: Request):
    studio.video_guard(request)
    return store_draft(n, payload)


def store_draft(n, payload):
    """Check a draft against the owner's standards and save it as ready. Used by the page and the daily auto-blog."""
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
        missing = standards(payload, row)
        if missing:
            raise HTTPException(422, "The post does not meet your blog standards yet. It still needs: " + "; ".join(missing) + ".")
        db.execute("UPDATE blog_posts SET title=?, slug=?, description=?, body=?, image=?, status='ready', updated=? WHERE n=?",
                   (payload.title, payload.slug, payload.description, fit_pictures(payload.body), payload.image,
                    datetime.date.today().isoformat(), n))
        return overview(db)


@router.post("/api/v1/blog/{n}/publish")
def publish(n: int, request: Request):
    studio.video_guard(request)
    return publish_post(n)


def publish_post(n):
    """Put a ready post on keepitrealnow.com. Used by the Publish button and the daily auto-blog."""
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
