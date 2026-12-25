"""Owner-only PDF Ideas: find problems people are asking about, keep a shortlist, make a PDF guide.

Find ideas searches forums and the wider web (last year only) for a topic and
keeps the real questions it finds, each with the pages that asked it. Every idea
is then checked three ways: does Google offer it as a search suggestion, how
many comments its Reddit thread has, and do similar guides already sell in
shops. The interest score is worked out here from that evidence and each idea
carries its proof in plain words. It is an estimate of interest, never a sales
forecast. A guide is plain writing saved as title, subtitle and sections; the
PDF is laid out from it each time it is downloaded.

Nothing is published on the writer's word. The Editor-in-Chief has three gates:
measurable checks run here on every guide, a written review from an editor who
did not write it, and the owner's own approval, which is refused until the
first two pass. Until then every page of the PDF is stamped DRAFT.

A guide can also carry printable pages (checklists, write-in questions, blank
tracker tables) and a list of sources. Each source link is opened once when the
guide is saved, and a link that does not open fails the editor's checks.

To be found by buyers, a guide can name the phrases people search for. The main
one must appear on the cover (title, subtitle or the short line above the
title), and all of them are written into the PDF file's own details along with
the publisher. A closing line can point readers to the publisher's website.

Listing a guide in a store: the store's own page opens /store-relay, which
reads the approved PDF and its cover picture as the signed-in owner and passes
them back to that tab only. A guide that is not approved is never handed over.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import datetime
import io
import json
import os
import re
import uuid
import shutil
import sqlite3
from pathlib import Path
from typing import Annotated, Literal, Optional
from urllib.parse import urlparse
from xml.sax.saxutils import escape

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, ValidationError

from backend import growth_api, live_research
from backend import photo_video_api as studio

router = APIRouter()
TOPICS = ["Parenting", "Health and wellness", "Money and budgeting", "Home and organizing", "Cooking and food",
          "Pets", "School and learning", "Relationships", "Small business", "Retirement"]
FORUM_SEARCHES = ["{} how do I get my", "{} how do I stop my", "{} what should I do when my", "{} why does my",
                  "{} how do I help my", "{} is it normal", "{} how can I"]
OPEN_SEARCHES = ["{} how to deal with", "{} common problems how to fix", "{} biggest struggles how do I"]
FORUM_SITES = ["reddit.com", "quora.com", "mumsnet.com", "stackexchange.com"]
SHOPS = {"etsy.com": "Etsy", "amazon.com": "Amazon", "gumroad.com": "Gumroad", "payhip.com": "Payhip"}
FORUMS = ("reddit.", "quora.", "facebook.", "mumsnet.", "stackexchange.", "forum")
STUCK = re.compile(r"\b(struggl\w*|help|can't|cannot|won't|worried|stuck|stop|fix|overwhelm\w*|afraid|tired of|no idea)\b", re.I)
# Only questions from someone who wants help with their own problem; "How many members does this group have?" is not one.
ASKS = re.compile(r"^(how (do|can|should|would) (i|you|we)|how to|what (should|do|can) (i|you|we)|"
                  r"why (does|is|do|are|won't|can't) (my|our)|should (i|we)|is it (normal|ok|okay|safe|bad)|"
                  r"can (i|we|my)|when should (i|we|my))\b", re.I)
JUNK = re.compile(r"reddit|quora|youtube|\br/|forum|anyone|this (post|page|site)|click|subscribe|sign up|log ?in", re.I)
# Questions from the wrong side of a topic: a child asking about their parents is not a parent's problem.
WRONG_SIDE = {"parenting": re.compile(r"\b(my|your) (parents?|mom|mum|dad|mother|father)\b(?!-in-law)", re.I)}
FILLER = set("a an and are be can do does for from get how i in is it my of on or should that the this to what when "
             "where which who why will with would you your".split())
NOTE = "This guide shares general information. It is not medical, legal or financial advice."
STATUSES = ("new", "saved", "wanted", "ready")
BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0"}


def database():
    db = growth_api.database()
    db.execute("""CREATE TABLE IF NOT EXISTS pdf_ideas (id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT NOT NULL,
        problem TEXT NOT NULL, score INTEGER NOT NULL, sources TEXT NOT NULL, status TEXT NOT NULL, guide TEXT, made TEXT)""")
    have = {row["name"] for row in db.execute("PRAGMA table_info(pdf_ideas)")}
    for column in ("proof", "review", "approved", "links", "store", "video"):
        if column not in have:
            db.execute("ALTER TABLE pdf_ideas ADD COLUMN %s TEXT" % column)
    return db


def site(url):
    return re.sub(r"^www\.", "", urlparse(url).netloc.lower())


def questions(text):
    """The questions inside a search result's title or snippet, tidied."""
    found = []
    for piece in re.split(r"(?<=[.?!:])\s+|\s[|·–—-]\s|\n", text or ""):
        piece = re.sub(r"^\W*(Q?\d{1,2}[.):]\s*)?", "", re.sub(r"\s+", " ", piece)).strip(" .:\"'“”‘’*#>")
        asked = piece.endswith("?") or piece.lower().startswith("how to ")
        if asked and 25 <= len(piece) <= 140 and ASKS.match(piece) and not JUNK.search(piece) and len(words(piece)) >= 3:
            found.append(piece[0].upper() + piece[1:])
    return found


def plain_words(question):
    return [word for word in re.findall(r"[a-z']{3,}|\d+", question.lower()) if word not in FILLER]


def words(question):
    """The question's key words with endings trimmed, so 'listening' and 'kids' match 'listen' and 'kid'."""
    def trim(word):
        return next((word[:-len(end)] for end in ("ing", "ed", "es", "s") if word.endswith(end) and len(word) - len(end) >= 3), word)
    return {trim(word) for word in plain_words(question)}


def alike(one, other):
    return bool(one and other) and len(one & other) / len(one | other) >= 0.5


def search_key():
    return os.getenv("TAVILY_API_KEY", "").strip()


def search(query, domains=None):
    """Pages for a query as title, snippet, url. With the search key: last year only, kept to the given sites."""
    if not search_key():
        return live_research.research(query, max_results=8).research_sources
    from backend import pilot_budget
    pilot_budget.research('pdf-basic-search')
    try:
        sent = {"query": query, "max_results": 10, "search_depth": "basic", "time_range": "year"}
        if domains:
            sent["include_domains"] = list(domains)
        reply = requests.post(live_research.TAVILY_ENDPOINT, headers={"Authorization": "Bearer " + search_key()},
                              json=sent, timeout=(3, 12))
        results = (reply.json().get("results") or []) if reply.status_code == 200 else []
    except (requests.RequestException, ValueError, AttributeError):
        return []
    return [{"title": str(r.get("title") or "")[:200], "snippet": str(r.get("content") or "")[:1500],
             "url": str(r.get("url") or "")} for r in results if isinstance(r, dict)]


def google_suggestions(question):
    """What Google offers people who start typing this question, or None when the check could not run."""
    start = " ".join(re.sub(r"[^\w' ]", " ", question.lower()).split()[:6])
    try:
        reply = requests.get("https://suggestqueries.google.com/complete/search", headers=BROWSER, timeout=5,
                             params={"client": "firefox", "hl": "en", "q": start})
        return [str(item) for item in reply.json()[1]] if reply.status_code == 200 else None
    except (requests.RequestException, ValueError, IndexError, TypeError):
        return None


def reddit_comments(url):
    """How many comments a Reddit thread has, or None when Reddit would not say."""
    thread = re.search(r"reddit\.com/(?:r/[^/]+/)?comments/([a-z0-9]+)", url)
    if not thread:
        return None
    try:
        reply = requests.get("https://www.reddit.com/comments/%s.json" % thread.group(1), headers=BROWSER, timeout=6,
                             params={"limit": 1, "raw_json": 1})
        return int(reply.json()[0]["data"]["children"][0]["data"]["num_comments"]) if reply.status_code == 200 else None
    except (requests.RequestException, ValueError, LookupError, TypeError):
        return None


def shops_selling(group):
    """Shops where a guide, printable or book on this problem is already listed. Needs the search key."""
    if not search_key():
        return []
    found = []
    for page in search(" ".join(plain_words(group["problem"])) + " printable guide", SHOPS):
        name = next((label for host, label in SHOPS.items() if site(page["url"]).endswith(host)), None)
        if name and name not in found and len(words(page["title"]) & group["key"]) >= max(2, -(-len(group["key"]) * 2 // 5)):
            found.append(name)
    return found


def judge(group):
    """The interest score, 30 to 98, and the proof behind it in plain words."""
    pages, proof = group["pages"], []
    sites = {site(page["url"]) for page in pages}
    points = 30 + (5 if len(sites) > 1 else 0)
    if len(pages) > 1:
        points += min(10 * (len(pages) - 1), 20)
        proof.append("Asked in %d places" % len(pages))
    if any(mark in name for name in sites for mark in FORUMS):
        points += 10
        proof.append("Asked on a forum")
    if group.get("google"):
        points += 20
        proof.append("Google suggests it")
    comments = group.get("comments") or 0
    if comments >= 5:
        points += 15 if comments >= 100 else 10 if comments >= 25 else 5
        proof.append("%d comments on Reddit" % comments)
    if group.get("shops"):
        points += 15
        proof.append("Similar guides sell on " + " and ".join(group["shops"]))
    if STUCK.search(" ".join(page["text"] for page in pages)):
        points += 5
        proof.append("People sound stuck")
    return min(points, 98), proof


def find_ideas(topic):
    """Search for the topic, group the same question asked in different places, then check and score each one.

    Returns the ideas and which outside checks answered, so the page can say when one did not run.
    """
    wrong_side, groups = WRONG_SIDE.get(topic.lower()), []
    jobs = [(text.format(topic), FORUM_SITES) for text in FORUM_SEARCHES] + [(text.format(topic), None) for text in OPEN_SEARCHES]
    with ThreadPoolExecutor(8) as pool:
        for pages in pool.map(lambda job: search(*job), jobs):
            for source in pages:
                url = str(source.get("url") or "")
                if not url.startswith(("https://", "http://")):
                    continue
                both = "%s\n%s" % (source.get("title") or "", source.get("snippet") or "")
                for question in questions(both):
                    if wrong_side and wrong_side.search(question):
                        continue
                    key = words(question)
                    group = next((g for g in groups if alike(key, g["key"])), None)
                    if not group:
                        group = {"problem": question, "key": key, "pages": []}
                        groups.append(group)
                    if all(page["url"] != url for page in group["pages"]):
                        group["pages"].append({"url": url, "text": both})
        groups = sorted(groups, key=lambda g: -judge(g)[0])[:20]
        suggested = list(pool.map(lambda g: google_suggestions(g["problem"]), groups))
        threads = [next((page["url"] for page in g["pages"] if "reddit.com" in page["url"]), "") for g in groups]
        counted = list(pool.map(reddit_comments, threads))
        for group, offers, comments in zip(groups, suggested, counted):
            group["google"] = any(alike(group["key"], words(offer)) for offer in offers or [])
            group["comments"] = comments
        groups.sort(key=lambda g: -judge(g)[0])
        for group, shops in zip(groups[:6], pool.map(shops_selling, groups[:6])):
            group["shops"] = shops
    checks = {"google": any(offers is not None for offers in suggested),
              "reddit": not any(threads) or any(comments is not None for comments in counted),
              "shops": bool(search_key())}
    ideas = []
    for group in groups:
        points, proof = judge(group)
        ideas.append({"problem": group["problem"], "score": points, "proof": proof,
                      "sources": [{"site": site(page["url"]), "url": page["url"]} for page in group["pages"][:5]]})
    return sorted(ideas, key=lambda idea: -idea["score"]), checks


def overview(db):
    rows = []
    for row in db.execute("SELECT id, topic, problem, score, sources, status, guide, proof, review, approved, links, store, video "
                          "FROM pdf_ideas ORDER BY score DESC, id").fetchall():
        idea = dict(row)
        idea["sources"], idea["proof"] = json.loads(idea["sources"]), json.loads(idea["proof"] or "[]")
        guide, review, approved, links = idea.pop("guide"), idea.pop("review"), idea.pop("approved"), idea.pop("links")
        idea["title"] = json.loads(guide)["title"] if guide else None
        idea["editor"] = editor(json.loads(guide), idea["problem"], review, approved, links) if guide else None
        sold = idea["store"] and idea["editor"] and idea["editor"]["state"] == "approved"
        links = tracked_links(db, idea["store"], idea["title"]) if sold else {}
        idea["market"] = market_kit(json.loads(guide), idea["problem"], idea["store"],
                                    blog_post(db, idea["store"], links.get("blog")), links) if sold else None
        rows.append(idea)
    return {"topics": TOPICS, "writer": bool(writer_key()),
            "ideas": [idea for idea in rows if idea["status"] == "new"],
            "saved": [idea for idea in rows if idea["status"] != "new"]}


def find(db, idea_id):
    row = db.execute("SELECT * FROM pdf_ideas WHERE id=?", (idea_id,)).fetchone()
    if not row:
        raise HTTPException(404, "That idea is not on the list any more.")
    return row


Line = Annotated[str, Field(min_length=2, max_length=400)]


class BlankTable(BaseModel):
    columns: list[Annotated[str, Field(min_length=1, max_length=40)]] = Field(min_length=2, max_length=6)
    rows: int = Field(ge=1, le=30)


class Section(BaseModel):
    heading: str = Field(min_length=3, max_length=90)
    body: list[str] = Field(min_length=1, max_length=12)
    steps: list[str] = Field(default_factory=list, max_length=12)
    checklist: list[Line] = Field(default_factory=list, max_length=20)     # tick boxes
    lines: list[Line] = Field(default_factory=list, max_length=12)         # questions with room to write
    table: Optional[BlankTable] = None                                     # a blank tracker to fill in
    printable: bool = False                                                # gets a page of its own


class Source(BaseModel):
    name: str = Field(min_length=2, max_length=90)
    title: str = Field(min_length=2, max_length=160)
    url: str = Field(max_length=300, pattern=r"^https://[^\s<>\"]+$")
    supports: str = Field(min_length=5, max_length=300)


class Guide(BaseModel):
    title: str = Field(min_length=8, max_length=70)
    subtitle: str = Field(min_length=8, max_length=140)
    sections: list[Section] = Field(min_length=3, max_length=24)
    sources: list[Source] = Field(default_factory=list, max_length=12)
    kicker: Optional[str] = Field(default=None, min_length=3, max_length=40)        # short line above the title on the cover
    keywords: list[Annotated[str, Field(min_length=3, max_length=60)]] = Field(default_factory=list, max_length=12)
    author: Optional[str] = Field(default=None, min_length=2, max_length=80)         # the publisher's name
    website: Optional[str] = Field(default=None, max_length=120, pattern=r"^https://[^\s<>\"]+$")


class Review(BaseModel):
    verdict: Literal["pass", "changes"]
    notes: list[Annotated[str, Field(min_length=3, max_length=500)]] = Field(default_factory=list, max_length=20)


class Store(BaseModel):
    link: str = Field(min_length=12, max_length=300, pattern=r"^https://[^\s<>\"']+$")     # the page where the guide is sold


class Openings(BaseModel):
    """Spoken opening lines for the guide's videos, written for the worried reader. They take turns, one per video."""
    hooks: list[Annotated[str, Field(min_length=8, max_length=100, pattern=r"^[^\r\n]+$")]] = Field(min_length=1, max_length=6)


class Topic(BaseModel):
    topic: str = Field(min_length=2, max_length=60, pattern=r"^[\w '&,-]+$")


def writer_key():
    key = os.getenv("OPENAI_API_KEY", "").strip()
    return "" if key == "sk-REPLACE-ME" else key


def write_guide(problem):
    """Have the AI writer draft the guide. Raises ValueError when the draft is not usable."""
    from openai import OpenAI
    from backend import pilot_budget
    pilot_budget.writing(os.getenv('OPENAI_MODEL', 'gpt-4o'), problem, 4000)
    reply = OpenAI(api_key=writer_key(), timeout=90, max_retries=0).chat.completions.create(
        model=os.getenv("OPENAI_MODEL", "gpt-4o"), temperature=0.6, max_tokens=4000,
        response_format={"type": "json_object"},
        messages=[{"role": "system", "content": (
            "You write short, practical PDF guides for ordinary readers in plain words. Never invent statistics, "
            "studies, quotes, names or sources; give sensible steps and say when to ask a professional. Return JSON: "
            '{"title": short punchy title under 60 characters, "subtitle": one line, "sections": [6 to 9 of '
            '{"heading": text, "body": [2 to 4 paragraphs], "steps": [0 to 7 short action steps]}]}.')},
            {"role": "user", "content": "Write the guide that solves this problem people are asking about: " + problem}])
    try:
        return Guide.model_validate_json(reply.choices[0].message.content or "")
    except ValidationError as error:
        raise ValueError("unusable draft") from error


def short(text, limit):
    """The text cut to fit, ending on a whole sentence when one fits and on a whole word when not."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    stop = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[:stop + 1] if stop > limit // 2 else cut[:limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def blog_title(problem, count):
    """A blog headline that keeps the words people search for and promises a number of things to try."""
    start = re.sub(r"^how (do|can|should|would) (i|you|we)\b", "How to", problem.strip().rstrip("?."), flags=re.I)
    return short("%s: %d Things to Try This Week" % (start[0].upper() + start[1:], count), 120)


def tracked_links(db, store, name):
    """The guide's own counted link for each channel (X, Pinterest, blog, videos), or {} before Analytics is set up."""
    from backend import product_results
    try:
        return product_results.links_for(db, store, name)
    except sqlite3.OperationalError:
        return {}


def blog_post(db, link, counted=None):
    """Where the Blog Writer stands on the post that points to this store link (or its counted blog link), or None."""
    try:
        row = db.execute("SELECT n, title, status, url FROM blog_posts WHERE link IN (?,?) ORDER BY n LIMIT 1",
                         (link, counted or link)).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(row) if row else None


def market_kit(guide, problem, link, blog=None, links=None):
    """Ready-to-post marketing for a guide on sale: an X thread, a Pinterest pin and where its blog post stands.

    Every word comes from the approved guide, so nothing here says more than the editor already passed."""
    tips = [section for section in guide["sections"] if section.get("steps") and not section.get("printable")][:3]
    pages = sum(1 for section in guide["sections"] if section.get("printable"))
    links = links or {}
    store, link = link, links.get("x", link)        # each channel sends people through its own counted link
    question = problem.strip()
    question += "" if question[-1] in "?.!" else "?"
    thread = [short("%s Here is where to start. \U0001F9F5" % question, 280)]
    thread += [short("Step %d: %s. %s" % (number, section["heading"].rstrip(".:"), section["steps"][0]), 280)
               for number, section in enumerate(tips, 1)]
    thread.append(short("The full plan%s is in my guide, %s:" % (", with %d printable page%s," % (pages, "" if pages == 1 else "s")
                                                                 if pages else "", guide["title"]), 280 - len(link) - 1) + " " + link)
    if blog and blog.get("url"):
        thread.append("More free tips are on the blog: " + blog["url"])
    words_line = ", ".join(guide.get("keywords") or [])
    pin = {"title": short("%s: %s" % (guide["title"], guide["subtitle"].split(":")[0]), 100),
           "description": short(" ".join(part for part in (
               question, guide["subtitle"][0].upper() + guide["subtitle"][1:].rstrip(".") + ".",
               "Includes %d printable page%s." % (pages, "" if pages == 1 else "s") if pages else "",
               "Topics: %s." % words_line if words_line else "") if part), 500),
           "link": links.get("pinterest", store)}
    return {"thread": thread, "pin": pin, "blog": blog, "links": links}


def guide_pictures(guide):
    """Up to three pictures for a video about the guide: its cover and two of its printable pages (or its first pages)."""
    import pypdfium2
    document = pypdfium2.PdfDocument(pdf(guide))
    pages = [document[index].get_textpage().get_text_range().lower() for index in range(len(document))]
    chosen = [0]
    for section in guide["sections"]:
        name = re.sub(r"^printable:\s*", "", section["heading"], flags=re.I).lower()
        found = [index for index, words_on in enumerate(pages) if index and name in " ".join(words_on.split())]
        if section.get("printable") and found and found[-1] not in chosen:
            chosen.append(found[-1])
    chosen = (chosen[:2] + chosen[-1:] if len(chosen) > 3 else chosen) if len(chosen) > 1 else list(range(min(3, len(pages))))
    from PIL import Image, ImageChops
    pictures = []
    for index in chosen:
        picture = document[index].render(scale=2).to_pil().convert("RGB")
        box = ImageChops.difference(picture, Image.new("RGB", picture.size, "white")).getbbox() if index else None
        if box:                                     # an inside page: keep the writing, drop the empty paper around it
            top, bottom = max(0, box[1] - 60), min(picture.height, max(box[3] - 110, box[1] + 400) + 60)
            words_box = ImageChops.difference(picture.crop((0, top, picture.width, bottom)),
                                              Image.new("RGB", (picture.width, bottom - top), "white")).getbbox()
            picture = picture.crop((max(0, words_box[0] - 60), top, min(picture.width, words_box[2] + 60), top + words_box[3] + 60))
        pictures.append(picture)
    return pictures


def video_product(guide, link, problem="", hooks=None):
    """What the video maker says about the guide. The openings speak to the reader's problem; the rest comes from the guide."""
    tips = [section for section in guide["sections"] if section.get("steps") and not section.get("printable")]
    plan = guide["subtitle"].split(":")[-1].strip()
    return {"name": short(guide["title"], 80), "destination": link, "feature": short(plan[0].upper() + plan[1:], 120),
            "prompt": short("Start here: %s." % tips[0]["heading"].rstrip(".:"), 100) if tips else "",
            "affiliate": False, "offer": "",
            "hooks": list(hooks) if hooks else [short("Still asking yourself: %s" % problem.strip(), 100)] if problem.strip() else [],
            "cover_text": short(guide["kicker"].capitalize(), 40) if guide.get("kicker") else ""}


PROMISES = re.compile(r"\b(guarantee[ds]?|cures?|cured|miracle|never fails?|risk[- ]free|proven to|secret (trick|method|formula)|"
                      r"doctors (hate|don't want))\b|100\s?%", re.I)
UNSOURCED = re.compile(r"\d+(\.\d+)?\s?(%|percent)|\b(stud(y|ies) (shows?|found|suggests?)|research (shows|suggests|found)|"
                       r"experts (say|agree)|scientists (say|found)|statistics show|according to)\b", re.I)
QUOTED = re.compile(r"[\"“][^\"”]{15,}[\"”]")
LEFTOVER = re.compile(r"lorem ipsum|\b(tbd|todo|xxx)\b|\[[^\]]*\]|as an ai\b|language model|insert [\w ]+ here", re.I)
SENSITIVE = {"medicine or health treatment": r"medicat|dosage|\bdose|prescri|supplement|diagnos|symptom|fasting|weight loss",
             "mental health crisis": r"suicid|self[- ]harm|overdose|abuse",
             "legal matters": r"lawsuit|legal advice|custody|attorney|lawyer",
             "money decisions": r"\binvest|\bloan|\bdebt|\btax(es)?\b|credit score|bankruptcy"}


def section_text(section):
    return [section["heading"]] + section["body"] + section.get("steps", []) + section.get("checklist", []) + section.get("lines", [])


def link_opens(url):
    """Whether a source link answers. A site that turns robots away (401, 403, 429) still counts as there."""
    try:
        reply = requests.get(url, headers=BROWSER, timeout=8, stream=True)
        reply.close()
        return reply.status_code < 400 or reply.status_code in (401, 403, 405, 429)
    except requests.RequestException:
        return False


def editor_checks(guide, problem, links=None):
    """The Editor-in-Chief's measurable checks. Each one is a fact about the text, never an opinion."""
    parts = [section_text(section) for section in guide["sections"]]
    fill_in = {section["heading"] for section in guide["sections"]
               if section.get("printable") or section.get("table") or section.get("checklist") or section.get("lines")}
    paragraphs = [text for section in guide["sections"] for text in section["body"]]
    front = " ".join([guide["title"], guide["subtitle"], guide.get("kicker") or ""])
    text = " ".join([front] + [piece for part in parts for piece in part])
    keywords = guide.get("keywords") or []
    count = len(text.split())
    sentences = [piece for piece in re.split(r"(?<=[.?!])\s+", " ".join(paragraphs)) if piece.strip()]
    average = sum(len(piece.split()) for piece in sentences) / max(len(sentences), 1)
    thin = [part[0] for part in parts if part[0] not in fill_in and len(" ".join(part[1:]).split()) < 40]
    sources = guide.get("sources") or []
    dead = [source["name"] for source in sources if not (links or {}).get(source["url"])]
    repeats = len(paragraphs) - len({" ".join(piece.lower().split()) for piece in paragraphs})

    def found(pattern):
        return sorted({match.group(0).strip().lower() for match in pattern.finditer(text)})[:5]

    def check(name, ok, detail):
        return {"name": name, "ok": bool(ok), "detail": detail}

    try:
        pages = "It lays out as a PDF" if pdf(guide, draft=True)[:4] == b"%PDF" else ""
    except Exception:
        pages = ""
    promises, numbers, quotes, leftovers = found(PROMISES), found(UNSOURCED), found(QUOTED), found(LEFTOVER)
    return [
        check("Long enough to sell", count >= 800, "%d words (needs 800 or more)" % count),
        check("Every chapter has real content", not thin, "Too short: " + "; ".join(thin) if thin else "All chapters have 40 words or more"),
        check("No promises or cure claims", not promises, "Found: " + ", ".join(promises) if promises else "None found"),
        check("No statistics or studies without a source", not numbers, "Found: " + ", ".join(numbers) if numbers else "None found"),
        check("No quotes that would need checking", not quotes, "Found %d quoted passage(s)" % len(quotes) if quotes else "None found"),
        check("No leftover placeholder or AI wording", not leftovers, "Found: " + ", ".join(leftovers) if leftovers else "None found"),
        check("No repeated paragraphs", not repeats, "%d repeated" % repeats if repeats else "None repeated"),
        check("Plain language", average <= 22, "Average sentence is %d words (22 or fewer is easy to read)" % round(average)),
        check("Title fits the problem", len(words(guide["title"] + " " + guide["subtitle"]) & words(problem)) >= 2,
              "Compared with: " + problem),
        check("The PDF builds", pages, pages or "The PDF could not be laid out"),
        check("Main search phrase is on the cover", not keywords or words(keywords[0]) <= words(front),
              "No search phrases listed" if not keywords else "Main phrase: " + keywords[0]),
        check("Every source link opens", not dead, "Did not open: " + "; ".join(dead) if dead else
              "%d of %d opened when the guide was saved" % (len(sources), len(sources)) if sources else "No sources listed"),
    ]


def editor(guide, problem, review, approved, links=None):
    """Where a guide stands with the Editor-in-Chief: fix, waiting (for the editor's review), ready (to approve) or approved."""
    checks = editor_checks(guide, problem, json.loads(links) if links else None)
    text = " ".join(piece for section in guide["sections"] for piece in section_text(section))
    review = json.loads(review) if review else None
    failed = [item["name"] for item in checks if not item["ok"]]
    state = ("fix" if failed or (review and review["verdict"] == "changes") else
             "waiting" if not review else "approved" if approved else "ready")
    return {"state": state, "checks": checks, "review": review, "approved": approved if state == "approved" else None,
            "sensitive": [name for name, pattern in SENSITIVE.items() if re.search(pattern, text, re.I)]}


def draw_cover(canvas, guide, width, height):
    """A loud cover drawn from the guide's own words: sunburst, big block title, a badge, an open book and a subtitle band."""
    import math
    from reportlab.lib.colors import HexColor
    from reportlab.pdfbase.pdfmetrics import stringWidth

    sun, ray, navy, pink, teal, white = (HexColor(code) for code in
                                         ("#FFD60A", "#FFB703", "#0B1F4B", "#FF2E63", "#08D9D6", "#FFFFFF"))
    band, middle = 150, width / 2

    def shape(points, fill, edge=None, line=3):
        path = canvas.beginPath()
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        path.close()
        canvas.setFillColor(fill)
        canvas.setStrokeColor(edge or fill)
        canvas.setLineWidth(line)
        canvas.drawPath(path, stroke=1 if edge else 0, fill=1)

    def burst(x, y, outer, inner, points, turn=0.0):
        return [(x + (outer if n % 2 == 0 else inner) * math.cos(turn + math.pi * n / points),
                 y + (outer if n % 2 == 0 else inner) * math.sin(turn + math.pi * n / points)) for n in range(points * 2)]

    def wrap(text, font, size, room):
        lines, line = [], ""
        for word in text.split():
            longer = (line + " " + word).strip()
            if line and stringWidth(longer, font, size) > room:
                lines.append(line)
                line = word
            else:
                line = longer
        return lines + [line]

    canvas.saveState()
    canvas.setFillColor(sun)
    canvas.rect(0, 0, width, height, stroke=0, fill=1)
    heart = (middle, band + 150)                                   # the rays fan out from behind the book
    for n in range(0, 28, 2):
        start, end = 2 * math.pi * n / 28, 2 * math.pi * (n + 1) / 28
        shape([heart, (heart[0] + 1000 * math.cos(start), heart[1] + 1000 * math.sin(start)),
               (heart[0] + 1000 * math.cos(end), heart[1] + 1000 * math.sin(end))], ray)

    # The title, as big as fits in four lines or fewer, with its last line knocked out of a pink block.
    title, room = guide["title"].upper(), width - 96
    for size in range(92 if not guide.get("kicker") else 86, 30, -2):
        lines = wrap(title, "Helvetica-Bold", size, room)
        if len(lines) > 1 and len(lines[-1]) <= 3 and " " in lines[-2]:      # never leave "9" alone on the last line
            lines[-2], word = lines[-2].rsplit(" ", 1)
            lines[-1] = word + " " + lines[-1]
        if len(lines) <= 4 and all(stringWidth(line, "Helvetica-Bold", size) <= room for line in lines):
            break
    kicker = (guide.get("kicker") or "").upper()
    if kicker:                                                     # the search phrase, on a dark pill above the title
        reach = stringWidth(kicker, "Helvetica-Bold", 19) / 2 + 20
        canvas.setFillColor(navy)
        canvas.roundRect(middle - reach, height - 102, reach * 2, 34, 17, stroke=0, fill=1)
        canvas.setFillColor(sun)
        canvas.setFont("Helvetica-Bold", 19)
        canvas.drawCentredString(middle, height - 92, kicker)
    top = height - (132 if kicker else 96) - size * 0.74
    for n, line in enumerate(lines):
        base = top - n * size * 1.04
        if n == len(lines) - 1:
            reach = stringWidth(line, "Helvetica-Bold", size) / 2 + 18
            shape([(middle - reach - 8, base - size * 0.2), (middle + reach, base - size * 0.26),
                   (middle + reach + 8, base + size * 0.86), (middle - reach, base + size * 0.8)], pink, navy, 4)
        canvas.setFont("Helvetica-Bold", size)
        canvas.setFillColor(navy)
        canvas.drawCentredString(middle + 3, base - 3, line)       # a hard shadow
        canvas.setFillColor(white if n == len(lines) - 1 else navy)
        canvas.drawCentredString(middle, base, line)
    floor = top - (len(lines) - 1) * size * 1.04 - size * 0.3

    # An open book with stars flying out of it.
    x, y = middle, band + 42
    shape([(x, y + 14), (x - 150, y + 44), (x - 150, y + 144), (x, y + 114)], white, navy, 5)
    shape([(x, y + 14), (x + 150, y + 44), (x + 150, y + 144), (x, y + 114)], white, navy, 5)
    canvas.setStrokeColor(navy)
    canvas.setLineWidth(3)
    for row in range(4):
        canvas.line(x - 128, y + 64 + row * 18, x - 22, y + 43 + row * 18)
        canvas.line(x + 22, y + 43 + row * 18, x + 128, y + 64 + row * 18)
    sky = max(floor - (y + 150), 60)                               # the room between the book and the title
    for dx, lift, radius, colour, turn in ((-120, 0.30, 26, pink, 0.2), (-38, 0.62, 34, teal, 0.5), (60, 0.34, 22, white, 0.1),
                                           (132, 0.66, 30, pink, 0.7), (-185, 0.72, 18, white, 0.4), (195, 0.22, 16, teal, 0.9)):
        radius *= min(1, sky / 120)                                # smaller stars when the title leaves little sky
        rise = max(radius, radius + (sky - 2 * radius - 12) * lift)
        shape(burst(x + dx, y + 150 + rise, radius, radius * 0.42, 5, turn + math.pi / 2), colour, navy, 3)

    # A round badge counting the printable pages, when the guide has any.
    printable = sum(1 for section in guide["sections"] if section.get("printable"))
    if printable:
        bx, by = width - 104, band + 96
        shape(burst(bx, by, 82, 68, 18), pink, navy, 4)
        canvas.saveState()
        canvas.translate(bx, by)
        canvas.rotate(12)
        canvas.setFillColor(white)
        canvas.setFont("Helvetica-Bold", 44)
        canvas.drawCentredString(0, 6, str(printable))
        canvas.setFont("Helvetica-Bold", 12)
        canvas.drawCentredString(0, -12, "PRINTABLE")
        canvas.drawCentredString(0, -27, "PAGES INSIDE" if printable > 1 else "PAGE INSIDE")
        canvas.restoreState()

    # The subtitle on a dark band across the bottom.
    canvas.setFillColor(navy)
    canvas.rect(0, 0, width, band, stroke=0, fill=1)
    canvas.setFillColor(pink)
    canvas.rect(0, band, width, 10, stroke=0, fill=1)
    for size in (24, 21, 18, 16):
        words = wrap(guide["subtitle"], "Helvetica-Bold", size, width - 110)
        if len(words) <= 3:
            break
    site = re.sub(r"^https://(www\.)?|/$", "", guide.get("website") or "")
    lift = 10 if site else 0
    canvas.setFont("Helvetica-Bold", size)
    canvas.setFillColor(sun)
    for n, line in enumerate(words):
        canvas.drawCentredString(middle, band / 2 + lift + (len(words) - 1) * size * 0.62 - n * size * 1.24 - size * 0.3, line)
    if site:
        canvas.setFont("Helvetica-Bold", 12)
        canvas.setFillColor(white)
        canvas.drawCentredString(middle, 18, site)
    canvas.restoreState()


def pdf(guide, draft=False):
    """Lay the guide out as a letter-size PDF: a bold cover, contents, sections, page numbers. A draft is stamped on every page."""
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import (HRFlowable, KeepTogether, ListFlowable, ListItem, PageBreak, Paragraph,
                                    SimpleDocTemplate, Spacer, Table)

    green, ink = HexColor("#14513f"), HexColor("#1c302c")
    body = ParagraphStyle("body", fontName="Helvetica", fontSize=12, leading=18, textColor=ink, spaceAfter=10)
    head = ParagraphStyle("head", fontName="Helvetica-Bold", fontSize=20, leading=25, textColor=green, spaceBefore=22,
                          spaceAfter=12, keepWithNext=True)
    small = ParagraphStyle("small", parent=body, fontSize=10, leading=14)

    def footer(canvas, doc):
        if doc.page == 1:
            draw_cover(canvas, guide, *letter)
        else:
            canvas.setFont("Helvetica-Bold", 10)
            canvas.setFillColor(ink)
            canvas.drawCentredString(letter[0] / 2, 0.55 * inch, str(doc.page))
        if draft:
            if doc.page == 1:                                      # a white strip so the stamp reads on the cover
                canvas.setFillColor(HexColor("#ffffff"))
                canvas.rect(0, letter[1] - 0.8 * inch, letter[0], 0.8 * inch, stroke=0, fill=1)
            canvas.setFont("Helvetica-Bold", 11)
            canvas.setFillColor(HexColor("#9a2b1c"))
            canvas.drawCentredString(letter[0] / 2, letter[1] - 0.55 * inch, "DRAFT - not approved for publication")

    story = [Spacer(1, 1), PageBreak(), Paragraph("What is inside", head)]      # page 1 is the drawn cover
    story += [Paragraph("%d. %s" % (n, escape(section["heading"])), body) for n, section in enumerate(guide["sections"], 1)]
    rule, alone = HexColor("#91a69b"), False
    for n, section in enumerate(guide["sections"], 1):
        own_page = bool(section.get("printable"))
        story += [PageBreak()] * (n == 1 or own_page or alone) + [Paragraph("%d. %s" % (n, escape(section["heading"])), head)]
        alone = own_page
        story += [Paragraph(escape(text), body) for text in section["body"]]
        if section.get("steps"):
            story.append(ListFlowable([ListItem(Paragraph(escape(step), body)) for step in section["steps"]],
                                      bulletType="1", bulletFontName="Helvetica-Bold", bulletFontSize=12, leftIndent=22))
        if section.get("checklist"):      # an empty box to tick beside each line
            ticks = Table([[Table([[""]], colWidths=[11], rowHeights=[11], style=[("BOX", (0, 0), (-1, -1), 0.9, ink)]),
                            Paragraph(escape(item), body)] for item in section["checklist"]], colWidths=[0.32 * inch, 6.18 * inch])
            ticks.setStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                            ("TOPPADDING", (0, 0), (0, -1), 4), ("TOPPADDING", (1, 0), (1, -1), 0),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 0)])
            story.append(ticks)
        for prompt in section.get("lines") or []:
            story += [Paragraph(escape(prompt), body)] + [HRFlowable(width="100%", thickness=0.6, color=rule, spaceBefore=16, spaceAfter=4)] * 2
            story.append(Spacer(1, 8))
        if section.get("table"):
            columns, rows = section["table"]["columns"], section["table"]["rows"]
            grid = Table([[Paragraph("<b>%s</b>" % escape(name), small) for name in columns]] + [[""] * len(columns)] * rows,
                         colWidths=[6.5 * inch / len(columns)] * len(columns), rowHeights=[0.34 * inch] * (rows + 1), repeatRows=1)
            grid.setStyle([("GRID", (0, 0), (-1, -1), 0.6, rule), ("BACKGROUND", (0, 0), (-1, 0), HexColor("#e6efe9")),
                           ("VALIGN", (0, 0), (-1, -1), "MIDDLE")])
            story += [Spacer(1, 6), grid]
    if guide.get("sources"):
        story += [PageBreak(), Paragraph("Where this advice comes from", head),
                  Paragraph("The advice in this guide follows what these organizations tell parents. The links were checked "
                            "when this guide was made. Open them to read more.", body)]
        cite = ParagraphStyle("cite", parent=body, fontSize=10.5, leading=15, spaceAfter=9)
        for source in guide["sources"]:
            story.append(KeepTogether(Paragraph('<b>%s</b>: %s<br/>%s<br/><link href="%s" color="#14513f"><u>%s</u></link>' % (
                escape(source["name"]), escape(source["title"]), escape(source["supports"]),
                escape(source["url"], {'"': "&quot;"}), escape(source["url"])), cite)))
    story += [Spacer(1, 0.4 * inch), Paragraph(NOTE, small)]
    if guide.get("website"):
        story.append(Paragraph('More from %s: <link href="%s" color="#14513f"><u>%s</u></link>' % (
            escape(guide.get("author") or "the publisher"), escape(guide["website"], {'"': "&quot;"}), escape(guide["website"])), small))
    out = io.BytesIO()
    # The file's own details carry the full title, the publisher and the search phrases.
    SimpleDocTemplate(out, pagesize=letter, title="%s: %s" % (guide["title"], guide["subtitle"]),
                      author=guide.get("author") or "", subject=guide["subtitle"],
                      keywords=", ".join(guide.get("keywords") or []), leftMargin=inch, rightMargin=inch,
                      topMargin=inch, bottomMargin=inch).build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()


@router.get("/pdf-ideas")
def page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "pdf-ideas.html",
                        headers={"Cache-Control": "no-store"})


@router.get("/api/v1/pdf-ideas/writer-check")
def writer_check(request: Request):
    """One tiny request to the AI writer, to say plainly whether it answers and, if not, why. Writes nothing."""
    studio.video_guard(request)
    if not writer_key():
        return {"ok": False, "why": "No OpenAI key is set."}
    from openai import OpenAI
    try:
        from backend import pilot_budget
        pilot_budget.writing(os.getenv('OPENAI_MODEL', 'gpt-4o'), 'Say OK', 5, 'writer-check')
        OpenAI(api_key=writer_key(), timeout=20, max_retries=0).chat.completions.create(
            model=os.getenv("OPENAI_MODEL", "gpt-4o"), max_tokens=5, messages=[{"role": "user", "content": "Say OK"}])
        return {"ok": True, "model": os.getenv("OPENAI_MODEL", "gpt-4o")}
    except Exception as error:
        body = getattr(error, "body", None)
        code = body.get("code") if isinstance(body, dict) else None
        return {"ok": False, "error": type(error).__name__, "status": getattr(error, "status_code", None), "code": code,
                "model": os.getenv("OPENAI_MODEL", "gpt-4o")}


@router.get("/api/v1/pdf-ideas")
def read(request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        return overview(db)


def keep_new(db, topic, ideas):
    """Replace the unsaved ideas with a fresh search's, leaving out any already on the owner's list."""
    kept = {row["problem"].lower() for row in db.execute("SELECT problem FROM pdf_ideas WHERE status!='new'")}
    db.execute("DELETE FROM pdf_ideas WHERE status='new'")
    for idea in ideas:
        if idea["problem"].lower() not in kept:
            db.execute("INSERT INTO pdf_ideas (topic, problem, score, sources, proof, status, made) VALUES (?,?,?,?,?,'new',?)",
                       (topic, idea["problem"], idea["score"], json.dumps(idea["sources"]), json.dumps(idea["proof"]),
                        datetime.date.today().isoformat()))


@router.post("/api/v1/pdf-ideas/find")
def find_new(payload: Topic, request: Request):
    studio.video_guard(request)
    topic = payload.topic.strip()
    ideas, checks = find_ideas(topic)
    if not ideas:
        raise HTTPException(502, "The web search found no clear questions for that topic. Try another topic or try again in a minute.")
    with closing(database()) as db, db:
        keep_new(db, topic, ideas)
        return dict(overview(db), checks=checks)


@router.post("/api/v1/pdf-ideas/{idea_id}/save")
def save(idea_id: int, request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        if find(db, idea_id)["status"] == "new":
            db.execute("UPDATE pdf_ideas SET status='saved' WHERE id=?", (idea_id,))
        return overview(db)


@router.post("/api/v1/pdf-ideas/{idea_id}/drop")
def drop(idea_id: int, request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        find(db, idea_id)
        db.execute("DELETE FROM pdf_ideas WHERE id=?", (idea_id,))
        return overview(db)


@router.post("/api/v1/pdf-ideas/{idea_id}/guide")
def make_guide(idea_id: int, request: Request, payload: Optional[Guide] = None):
    """Save a finished guide, or have the AI writer draft one; with no writer the idea waits as 'wanted'."""
    studio.video_guard(request)
    with closing(database()) as db, db:
        row = find(db, idea_id)
        if payload is None and writer_key():
            try:
                payload = write_guide(row["problem"])
            except HTTPException:
                raise
            except Exception as error:
                import logging
                logging.getLogger(__name__).warning("PDF writer failed: %s %s", type(error).__name__,
                                                    getattr(error, "status_code", ""))
                raise HTTPException(502, "The writer did not finish the guide. Nothing was saved. Try again in a minute.")
        if payload is None:
            if row["status"] != "ready":
                db.execute("UPDATE pdf_ideas SET status='wanted' WHERE id=?", (idea_id,))
        else:
            # A new or rewritten guide starts over with the Editor-in-Chief.
            with ThreadPoolExecutor(6) as pool:
                urls = [source.url for source in payload.sources]
                links = dict(zip(urls, pool.map(link_opens, urls)))
            db.execute("UPDATE pdf_ideas SET status='ready', guide=?, links=?, review=NULL, approved=NULL WHERE id=?",
                       (payload.model_dump_json(), json.dumps(links), idea_id))
        return overview(db)


@router.get("/api/v1/pdf-ideas/{idea_id}/guide")
def read_guide(idea_id: int, request: Request):
    """The guide's own words and the problem it answers, for the editor to read."""
    studio.video_guard(request)
    with closing(database()) as db, db:
        row = find(db, idea_id)
    if not row["guide"]:
        raise HTTPException(409, "That guide is not written yet.")
    return {"problem": row["problem"], "guide": json.loads(row["guide"])}


@router.post("/api/v1/pdf-ideas/{idea_id}/review")
def review_guide(idea_id: int, payload: Review, request: Request):
    """Record the written review from an editor who did not write the guide. A new review needs a new approval."""
    studio.video_guard(request)
    with closing(database()) as db, db:
        if not find(db, idea_id)["guide"]:
            raise HTTPException(409, "That guide is not written yet.")
        saved = dict(payload.model_dump(), date=datetime.date.today().isoformat())
        db.execute("UPDATE pdf_ideas SET review=?, approved=NULL WHERE id=?", (json.dumps(saved), idea_id))
        return overview(db)


@router.post("/api/v1/pdf-ideas/{idea_id}/approve")
def approve(idea_id: int, request: Request):
    """The owner's approval for sale. Refused until the checks pass and the editor's review is a pass."""
    studio.video_guard(request)
    return approve_guide(idea_id)


def approve_guide(idea_id):
    with closing(database()) as db, db:
        row = find(db, idea_id)
        if not row["guide"]:
            raise HTTPException(409, "That guide is not written yet.")
        state = editor(json.loads(row["guide"]), row["problem"], row["review"], row["approved"], row["links"])["state"]
        if state == "fix":
            raise HTTPException(409, "The Editor-in-Chief found things to fix first. Nothing was approved.")
        if state == "waiting":
            raise HTTPException(409, "The Editor-in-Chief has not reviewed this guide yet. Nothing was approved.")
        db.execute("UPDATE pdf_ideas SET approved=? WHERE id=?", (datetime.date.today().isoformat(), idea_id))
        from backend import scoreboard                  # approved here: the same question on the Scoreboard is settled
        scoreboard.tables(db).execute("UPDATE proposals SET answer='yes', answered=? WHERE key=? AND answer IS NULL",
                                      (datetime.date.today().isoformat(), "guide-%d" % idea_id))
        return overview(db)


@router.post("/api/v1/pdf-ideas/{idea_id}/market")
def market(idea_id: int, payload: Store, request: Request):
    """Record where an approved guide is sold, put its blog post on the Blog Writer's list and draft its posts.

    Nothing is posted anywhere: this only prepares the words for the owner to read."""
    studio.video_guard(request)
    from backend import blog_writer, product_results
    for other in (blog_writer, product_results):
        with closing(other.database()) as ready, ready:
            pass                                # make sure the Blog Writer's list and the counted links exist
    with closing(database()) as db, db:
        row = find(db, idea_id)
        guide = json.loads(row["guide"]) if row["guide"] else None
        if not guide or editor(guide, row["problem"], row["review"], row["approved"], row["links"])["state"] != "approved":
            raise HTTPException(409, "Approve the guide for sale first. Nothing was changed.")
        db.execute("UPDATE pdf_ideas SET store=? WHERE id=?", (payload.link, idea_id))
        links = tracked_links(db, payload.link, guide["title"])
        if not blog_post(db, payload.link, links.get("blog")):
            count = sum(1 for section in guide["sections"] if section.get("steps") and not section.get("printable")) or 5
            question = short(row["problem"], 160)
            db.execute("INSERT INTO blog_posts (n, question, title, product, link, status) "
                       "SELECT COALESCE(MAX(n),0)+1,?,?,?,?,'to write' FROM blog_posts",
                       (question, blog_title(question, min(count, 7)), guide["title"], links.get("blog", payload.link)))
        return overview(db)


@router.post("/api/v1/pdf-ideas/{idea_id}/video")
def add_to_videos(idea_id: int, request: Request, payload: Optional[Openings] = None):
    """Add the guide on sale to the video maker's products, with its cover and printable pages as the pictures.

    This makes no video and posts nothing; the owner makes and posts videos in Owner Studio as for any product."""
    studio.video_guard(request)
    return to_videos(idea_id, payload)


def to_videos(idea_id, payload=None):
    from backend import campaign_api
    with closing(database()) as db, db:
        row = find(db, idea_id)
        guide = json.loads(row["guide"]) if row["guide"] else None
        if not guide or not row["store"] or editor(guide, row["problem"], row["review"], row["approved"], row["links"])["state"] != "approved":
            raise HTTPException(409, "Approve the guide and save its store link first. Nothing was changed.")
        with closing(campaign_api.database()) as products, products:
            kept = products.execute("SELECT data FROM products WHERE id=?", (row["video"] or "",)).fetchone()
            hooks = payload.hooks if payload else json.loads(kept["data"]).get("hooks") if kept else None
            said = video_product(guide, tracked_links(db, row["store"], guide["title"]).get("video", row["store"]),
                                 row["problem"], hooks)
            if any(PROMISES.search(hook) or UNSOURCED.search(hook) for hook in said["hooks"]):
                raise HTTPException(422, "An opening line makes a promise or quotes a number the guide cannot back. Nothing was changed.")
            if kept:                                # already there: never add the same guide twice, only renew its words
                if json.loads(kept["data"]).get("pins"):
                    said["pins"] = json.loads(kept["data"])["pins"]
                products.execute("UPDATE products SET data=? WHERE id=?", (json.dumps(said), row["video"]))
                return overview(db)
            key = uuid.uuid4().hex
            folder = campaign_api.root() / key
            folder.mkdir()
            try:
                for number, picture in enumerate(guide_pictures(guide)):
                    picture.thumbnail((1400, 1600))
                    picture.save(folder / ("%d.jpg" % number), quality=88)
                products.execute("INSERT INTO products VALUES (?,?)", (key, json.dumps(said)))
            except Exception:
                shutil.rmtree(folder, ignore_errors=True)
                raise HTTPException(502, "The guide's pictures could not be made. Nothing was added.")
        db.execute("UPDATE pdf_ideas SET video=? WHERE id=?", (key, idea_id))
        return overview(db)


@router.get("/store-relay", include_in_schema=False)
def store_relay():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "store-relay.html",
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


@router.get("/api/v1/pdf-ideas/{idea_id}/cover.jpg")
def cover(idea_id: int, request: Request):
    """The approved guide's cover as a picture, for a store listing."""
    studio.video_guard(request)
    with closing(database()) as db, db:
        row = find(db, idea_id)
    if not row["guide"]:
        raise HTTPException(409, "That guide is not written yet.")
    guide = json.loads(row["guide"])
    if editor(guide, row["problem"], row["review"], row["approved"], row["links"])["state"] != "approved":
        raise HTTPException(409, "That guide is not approved for sale yet.")
    import pypdfium2
    picture, out = pypdfium2.PdfDocument(pdf(guide))[0].render(scale=2.2).to_pil().convert("RGB"), io.BytesIO()
    picture.save(out, "JPEG", quality=90)
    return Response(out.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


def printable_pack(guide):
    """The guide's fill-in pages alone, as a smaller product: same cover style, no advice chapters."""
    def name(heading):
        bare = re.sub(r"(?i)^printable:\s*", "", heading).strip()
        return bare[:1].upper() + bare[1:]
    def alone(text):      # the pack is sold without the chapters, so pointers to them come out
        return re.sub(r"\s+(?:and\s+used\s+the\s+\w+(?:\s+\w+)?\s+in|using|with|from|in|see)\s+Chapter\s+\d+", "", text)

    def page(section):
        cleaned = {key: [alone(text) for text in section[key]] for key in ("body", "steps", "checklist", "lines") if section.get(key)}
        return dict(section, heading=name(section["heading"]), **cleaned)
    pages = [page(section) for section in guide["sections"] if section.get("printable")]
    if not pages:
        raise HTTPException(409, "That guide has no printable pages.")
    return dict(guide, kicker="Printable pack", sections=pages, sources=[],
                subtitle=short("The %d printable page%s from %s, ready to print at home"
                               % (len(pages), "s" * (len(pages) > 1), guide["title"]), 140))


def approved_guide(idea_id, request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        row = find(db, idea_id)
    if not row["guide"]:
        raise HTTPException(409, "That guide is not written yet.")
    guide = json.loads(row["guide"])
    if editor(guide, row["problem"], row["review"], row["approved"], row["links"])["state"] != "approved":
        raise HTTPException(409, "That guide is not approved for sale yet.")
    return guide


@router.get("/api/v1/pdf-ideas/{idea_id}/pack.pdf")
def pack(idea_id: int, request: Request):
    """Only the printable pages of an approved guide, to sell as a pack of its own."""
    guide = printable_pack(approved_guide(idea_id, request))
    name = (re.sub(r"[^A-Za-z0-9]+", "-", guide["title"]).strip("-") or "guide") + "-Printable-Pack"
    return Response(pdf(guide), media_type="application/pdf",
                    headers={"Content-Disposition": '%s; filename="%s.pdf"' % ("inline" if view else "attachment", name),
                             "Cache-Control": "no-store"})


@router.get("/api/v1/pdf-ideas/{idea_id}/pack.jpg")
def pack_picture(idea_id: int, request: Request, page: int = 1):
    """One page of the printable pack as a picture, for a store listing. Page 1 is the cover."""
    import pypdfium2
    document = pypdfium2.PdfDocument(pdf(printable_pack(approved_guide(idea_id, request))))
    if not 1 <= page <= len(document):
        raise HTTPException(404, "The pack has %d pages." % len(document))
    picture, out = document[page - 1].render(scale=2.2).to_pil().convert("RGB"), io.BytesIO()
    picture.save(out, "JPEG", quality=90)
    return Response(out.getvalue(), media_type="image/jpeg",
                    headers={"Cache-Control": "no-store", "X-Pack-Pages": str(len(document))})


@router.get("/api/v1/pdf-ideas/{idea_id}/guide.pdf")
def download(idea_id: int, request: Request, view: bool = False):
    """The guide as a PDF; with ?view=1 it opens in the browser instead of downloading."""
    studio.video_guard(request)
    with closing(database()) as db, db:
        row = find(db, idea_id)
    if not row["guide"]:
        raise HTTPException(409, "That guide is not written yet.")
    guide = json.loads(row["guide"])
    draft = editor(guide, row["problem"], row["review"], row["approved"], row["links"])["state"] != "approved"
    name = (re.sub(r"[^A-Za-z0-9]+", "-", guide["title"]).strip("-") or "guide") + ("-DRAFT" if draft else "")
    return Response(pdf(guide, draft), media_type="application/pdf",
                    headers={"Content-Disposition": '%s; filename="%s.pdf"' % ("inline" if view else "attachment", name),
                             "Cache-Control": "no-store"})
