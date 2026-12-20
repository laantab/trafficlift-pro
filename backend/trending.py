"""Owner-only Trending Now: what people are talking about this month, for a topic or a product.

Two free sources are read, each from the last 30 days only:
- Reddit's public search (top posts this month), with upvotes and comment counts.
- YouTube search through the owner's connected channel (most-viewed videos posted
  in the last 30 days), with view counts. A video that got far more views than its
  channel usually gets is marked as a breakout: its topic, not the channel, did the work.

"Why it works" asks Gemini (when GEMINI_API_KEY is set) to break a post's opening
into a reusable pattern and write one opening line for the owner's topic.

Results are ranked by how much attention they got, kept for six hours so the
same topic does not hit the sources again, and say plainly when a source did
not answer. A post can be sent to PDF Ideas as a saved idea, carrying its proof.
This is a measure of attention, never a promise of sales.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import datetime
import json
import math
import re
import sqlite3
import time
from pathlib import Path

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend import campaign_api, pdf_ideas
from backend import photo_video_api as studio

router = APIRouter()
DAY = 86400
KEEP = 6 * 3600
BROWSER = pdf_ideas.BROWSER
JUNK = re.compile(r"\b(nsfw|onlyfans|giveaway|promo code|discount code|subscribe)\b", re.I)


class Topic(BaseModel):
    topic: str = Field(min_length=2, max_length=60)


class Pick(BaseModel):
    topic: str = Field(min_length=2, max_length=60)
    title: str = Field(min_length=5, max_length=300)
    url: str = Field(pattern=r"^https://(www\.reddit\.com|www\.youtube\.com)/", max_length=500)
    proof: str = Field(default="", max_length=200)


def database():
    db = sqlite3.connect(campaign_api.root() / "trending.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS found (topic TEXT PRIMARY KEY, made REAL, data TEXT)")
    return db


def on_topic(topic, title):
    """True when the title shares enough of the topic's key words (most busy videos are about something else)."""
    key = pdf_ideas.words(topic)
    return bool(key) and len(key & pdf_ideas.words(title)) >= min(2, len(key))


def reddit_by_search(topic):
    """Reddit threads from the last month found through the web search, when Reddit blocks the server directly."""
    if not pdf_ideas.search_key():
        return None
    from backend import pilot_budget
    pilot_budget.research('trending-basic-search')
    try:
        reply = requests.post(pdf_ideas.live_research.TAVILY_ENDPOINT, timeout=(3, 12),
                              headers={"Authorization": "Bearer " + pdf_ideas.search_key()},
                              json={"query": topic, "max_results": 15, "search_depth": "basic", "time_range": "month",
                                    "include_domains": ["reddit.com"]})
        results = reply.json().get("results") or [] if reply.status_code == 200 else None
    except (requests.RequestException, ValueError, AttributeError):
        return None
    if results is None:
        return None
    found = []
    for result in results:
        url, title = str(result.get("url") or ""), re.sub(r"\s*:\s*r/\w+\s*$", "", str(result.get("title") or "")).strip()
        where = re.search(r"reddit\.com/r/(\w+)/comments/", url)
        if not where or not title or JUNK.search(title) or not on_topic(topic, title):
            continue
        found.append({"source": "Reddit", "where": "r/" + where.group(1), "title": title[:300],
                      "url": "https://www.reddit.com" + url.split("reddit.com", 1)[1], "date": "this month",
                      "numbers": "discussed this month", "weight": 300 * float(result.get("score") or 0.5),
                      "question": title.endswith("?")})
    return found


def reddit(topic):
    """Top Reddit posts about the topic from the last month, or None when Reddit would not answer."""
    try:
        reply = requests.get("https://www.reddit.com/search.json", headers=BROWSER, timeout=8,
                             params={"q": topic, "sort": "top", "t": "month", "limit": 40, "raw_json": 1,
                                     "include_over_18": "off", "type": "link"})
        if reply.status_code != 200:
            return reddit_by_search(topic)
        posts = [child["data"] for child in reply.json()["data"]["children"]]
    except (requests.RequestException, ValueError, LookupError, TypeError):
        return reddit_by_search(topic)
    cutoff, found = time.time() - 30 * DAY, []
    for post in posts:
        title = str(post.get("title") or "").strip()
        if post.get("over_18") or post.get("stickied") or float(post.get("created_utc") or 0) < cutoff:
            continue
        if not title or JUNK.search(title):
            continue
        upvotes, comments = int(post.get("score") or 0), int(post.get("num_comments") or 0)
        found.append({"source": "Reddit", "where": "r/" + str(post.get("subreddit") or ""), "title": title[:300],
                      "url": "https://www.reddit.com" + str(post.get("permalink") or ""),
                      "date": datetime.date.fromtimestamp(float(post["created_utc"])).isoformat(),
                      "numbers": "%d upvotes · %d comments" % (upvotes, comments),
                      "weight": upvotes + 3 * comments, "question": title.endswith("?")})
    return found


def youtube(topic):
    """Most-viewed YouTube videos about the topic from the last month, or None when YouTube is not connected."""
    from backend import youtube_publisher
    try:
        connection = youtube_publisher.credentials()
        since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        hits = youtube_publisher.api_get("search", connection, part="snippet", q=topic, type="video", order="relevance",
                                         publishedAfter=since, maxResults=25, safeSearch="strict",
                                         relevanceLanguage="en").get("items", [])
        ids = [hit["id"]["videoId"] for hit in hits if hit.get("id", {}).get("videoId")]
        stats = {item["id"]: item.get("statistics", {}) for item in youtube_publisher.api_get(
            "videos", connection, part="statistics", id=",".join(ids)).get("items", [])} if ids else {}
        channel_ids = sorted({hit["snippet"]["channelId"] for hit in hits if hit.get("snippet", {}).get("channelId")})
        usual = usual_views(youtube_publisher.api_get("channels", connection, part="statistics",
                                                      id=",".join(channel_ids[:50])).get("items", [])) if channel_ids else {}
    except Exception:
        return None
    found = []
    for hit in hits:
        video, snippet = hit.get("id", {}).get("videoId"), hit.get("snippet", {})
        title = re.sub(r"&#39;|&quot;|&amp;", lambda m: {"&#39;": "'", "&quot;": '"', "&amp;": "&"}[m.group()],
                       str(snippet.get("title") or "")).strip()
        if not video or not title or JUNK.search(title) or not on_topic(topic, title):
            continue
        views = int(stats.get(video, {}).get("viewCount") or 0)
        times = views / usual[snippet.get("channelId")] if usual.get(snippet.get("channelId")) else 0
        breakout = round(times) if times >= BREAKOUT else 0
        found.append({"source": "YouTube", "where": str(snippet.get("channelTitle") or "")[:80], "title": title[:300],
                      "url": "https://www.youtube.com/watch?v=" + video,
                      "date": str(snippet.get("publishedAt") or "")[:10],
                      "numbers": "{:,} views".format(views) + (" · %dx this channel's usual" % breakout if breakout else ""),
                      "weight": views / 100 * (3 if breakout else 1), "question": title.endswith("?"),
                      "breakout": breakout})
    return found


BREAKOUT = 3  # times a channel's usual views before a video counts as a breakout


def usual_views(channels):
    """Average views per video for each channel; channels that hide their numbers are left out."""
    usual = {}
    for channel in channels:
        stats = channel.get("statistics", {})
        views, videos = int(stats.get("viewCount") or 0), int(stats.get("videoCount") or 0)
        if views and videos and not stats.get("hiddenSubscriberCount"):
            usual[channel["id"]] = views / videos
    return usual


def rank(items):
    """Busiest first, with questions nudged up because they make the best guides and video openings."""
    for item in items:
        item["heat"] = min(99, max(1, round(18 * math.log10(1 + item["weight"]) + (8 if item["question"] else 0))))
    return sorted(items, key=lambda item: -item["heat"])


def look(topic):
    topic = " ".join(topic.split())
    with closing(database()) as db:
        row = db.execute("SELECT made, data FROM found WHERE topic=?", ("v3:" + topic.lower(),)).fetchone()
    if row and row["made"] > time.time() - KEEP:
        return json.loads(row["data"])
    with ThreadPoolExecutor(2) as pool:
        from_reddit, from_youtube = pool.map(lambda source: source(topic), (reddit, youtube))
    items = rank((from_reddit or []) + (from_youtube or []))
    for item in items:
        item.pop("weight", None)
    result = {"topic": topic, "checked": datetime.datetime.now().strftime("%b %d %Y, %I:%M %p"),
              "sources": {"Reddit": from_reddit is not None, "YouTube": from_youtube is not None},
              "items": items[:30]}
    if from_reddit is not None or from_youtube is not None:
        with closing(database()) as db, db:
            db.execute("INSERT OR REPLACE INTO found VALUES (?,?,?)", ("v3:" + topic.lower(), time.time(), json.dumps(result)))
    return result


# What people search for when they need each product; a product's own title rarely appears in posts.
SEARCH_FOR = {"day i was born": "birthday gift ideas", "comic book": "personalized gifts for kids",
              "missing moon": "bedtime stories for kids", "digital age": "teens screen time",
              "reader": "getting my kid to read", "season for everyone": "christmas journal",
              "slipper": "best slippers for men", "fasting": "intermittent fasting", "coloring": "coloring books"}


def product_topics():
    """Each product with the words to search for it."""
    from backend.autopilot import product_names
    found = []
    for key, name in sorted(product_names().items(), key=lambda p: p[1]):
        phrase = next((words for part, words in SEARCH_FOR.items() if part in name.lower()), name)
        found.append({"id": key, "name": name, "search": phrase})
    return found


@router.get("/trending")
def page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "trending.html", headers={"Cache-Control": "no-store"})


@router.get("/api/v1/trending/topics")
def topics(request: Request):
    studio.video_guard(request)
    return {"topics": pdf_ideas.TOPICS, "products": product_topics()}


@router.post("/api/v1/trending")
def trending(payload: Topic, request: Request):
    studio.video_guard(request)
    result = look(payload.topic)
    if not any(result["sources"].values()):
        raise HTTPException(502, "Reddit and YouTube did not answer just now. Please try again in a few minutes.")
    return result


@router.post("/api/v1/trending/to-pdf-ideas")
def to_pdf_ideas(payload: Pick, request: Request):
    """Keep a trending post as a saved PDF idea, with where it came from and how busy it was."""
    studio.video_guard(request)
    proof = ["Trending this month on " + ("Reddit" if "reddit.com" in payload.url else "YouTube")]
    if payload.proof:
        proof.append(payload.proof)
    with closing(pdf_ideas.database()) as db, db:
        if db.execute("SELECT 1 FROM pdf_ideas WHERE lower(problem)=?", (payload.title.lower(),)).fetchone():
            return {"saved": True, "already": True}
        db.execute("INSERT INTO pdf_ideas (topic, problem, score, sources, proof, status, made) VALUES (?,?,?,?,?,'saved',?)",
                   (payload.topic, payload.title, 60, json.dumps([{"site": pdf_ideas.site(payload.url), "url": payload.url}]),
                    json.dumps(proof), datetime.date.today().isoformat()))
    return {"saved": True, "already": False}


WHY = """A short-form video or post got far more attention than usual. Explain why its opening works, so the
pattern can be reused honestly for a different video.

POST TITLE: {title}
WHERE: {where}
OWNER'S TOPIC FOR THE NEW VIDEO: {topic}

Return only JSON with three fields:
- "pattern": the name of the hook pattern in 2 to 5 words (for example "Mistake you are making").
- "formula": two plain sentences anyone could fill in: what the opening says and why it stops a scroller.
- "opening": one spoken opening line of 10 to 22 words for a video about the owner's topic, using the same
  pattern. Say "you" or "your" early. Make no claim, promise, number, price or health benefit. No hashtags or emoji."""


class Why(BaseModel):
    topic: str = Field(min_length=2, max_length=60)
    title: str = Field(min_length=5, max_length=300)
    where: str = Field(default="", max_length=120)


@router.post("/api/v1/trending/why")
def why_it_works(payload: Why, request: Request):
    """Gemini's breakdown of one busy post's opening, plus one opening line for the owner's topic."""
    studio.video_guard(request)
    from backend import gemini_media
    if not gemini_media.key():
        raise HTTPException(503, "Gemini is not set up, so this button cannot explain posts yet.")
    import os
    model = os.getenv("GEMINI_TEXT_MODEL", "gemini-2.5-flash")
    body = {"contents": [{"parts": [{"text": WHY.format(**payload.model_dump())}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.5}}
    try:
        reply = requests.post(gemini_media.API % model, json=body, timeout=(5, 60),
                              headers={"x-goog-api-key": gemini_media.key()})
        found = json.loads(reply.json()["candidates"][0]["content"]["parts"][0]["text"])
        answer = {field: " ".join(str(found.get(field) or "").split())[:400] for field in ("pattern", "formula", "opening")}
    except (requests.RequestException, ValueError, LookupError, TypeError, AttributeError):
        answer = None
    if not answer or not all(answer.values()):
        raise HTTPException(502, "Gemini did not give a usable answer just now. Please try again.")
    return answer
