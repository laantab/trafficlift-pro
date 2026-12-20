"""Keeps the Blog Writer's list of topics from running dry (owner's go-ahead, 20 Dec 2026).

Once a day, before the auto-blog writes, if fewer than LOW topics are left it looks up what people are
asking right now (Trending Now: Reddit and YouTube) for each product already on the blog list, and adds
the best new questions as 'to write' posts pointing at that product's same counted link.

Rules: questions only (they make the best posts), plain length, no links, nothing about health, money or
the law, nothing that repeats a topic already on the list, at most PER_PRODUCT per product and MAX_NEW a
day. Looking things up is free (no paid AI); the post itself still goes through every blog check.
"""
from contextlib import closing
import datetime
import logging
import re

from backend import blog_writer as blog

log = logging.getLogger(__name__)
LOW = 6
MAX_NEW = 6
PER_PRODUCT = 2
TOUCHY = re.compile(r"\b(fasting|doctor|health|medical|medicine|drug|diet|weight|invest|loan|legal|lawyer|sue|debt|"
                    r"tax|suicid\w*|abuse|sex\w*|porn|kill|die|death|divorce|custody|politic\w*|religio\w*)\b", re.I)
JUNK = re.compile(r"https?://|www\.|\breddit\b|\bsubreddit\b|\bAMA\b|\bupvote|\[|\]|#|@", re.I)


def clean(title):
    """A trending title turned into a plain search question, or None."""
    text = " ".join(re.sub(r"[^\w\s'?,.-]", " ", str(title or "")).split())
    text = re.sub(r"\?+", "?", text).strip(" .,-")
    if not text.endswith("?") or JUNK.search(str(title)) or TOUCHY.search(text):
        return None
    words = text.split()
    if not 4 <= len(words) <= 18 or sum(w.isupper() and len(w) > 2 for w in words) > 1:
        return None
    return text[0].upper() + text[1:]


def same_topic(a, b):
    """True when two questions mean nearly the same thing."""
    x, y = blog.key_words(a), blog.key_words(b)
    return bool(x and y) and len(x & y) / min(len(x), len(y)) >= 0.6


def search_words(product, questions):
    from backend.trending import SEARCH_FOR
    found = next((words for part, words in SEARCH_FOR.items() if part in product.lower()), None)
    if found:
        return found
    common = {}
    for question in questions:
        for word in blog.key_words(question):
            common[word] = common.get(word, 0) + 1
    return " ".join(sorted(common, key=lambda w: (-common[w], -len(w)))[:3]) or product


def products(db):
    """[(product, link, [its questions])] from the blog list, the ones with the fewest posts waiting first."""
    groups = {}
    for row in db.execute("SELECT product, link, question, status FROM blog_posts"):
        group = groups.setdefault((row["product"], row["link"]), {"questions": [], "waiting": 0})
        group["questions"].append(row["question"])
        group["waiting"] += row["status"] == "to write"
    return [(product, link, g["questions"]) for (product, link), g in sorted(groups.items(), key=lambda i: i[1]["waiting"])
            if not TOUCHY.search(product) and not any(TOUCHY.search(q) for q in g["questions"][:1])]


def refill(look=None):
    """Add new topics when the list runs low. Returns the questions added."""
    from backend import auto_blog, pdf_ideas, trending
    look = look or trending.look
    with closing(blog.database()) as db:
        if auto_blog.topics_left(db) >= LOW:
            return []
        known = [row["question"] for row in db.execute("SELECT question FROM blog_posts")]
        candidates = products(db)
    added = []
    for product, link, questions in candidates:
        if len(added) >= MAX_NEW:
            break
        try:
            items = look(search_words(product, questions)).get("items", [])
        except Exception:
            log.exception("Topic finder: lookup failed for %s", product)
            continue
        mine = 0
        for item in items:
            question = clean(item.get("title"))
            if not question or any(same_topic(question, old) for old in known + added):
                continue
            with closing(blog.database()) as db, db:
                db.execute("INSERT INTO blog_posts (n, question, title, product, link, status, updated) "
                           "SELECT COALESCE(MAX(n),0)+1,?,?,?,?,'to write',? FROM blog_posts",
                           (question, pdf_ideas.blog_title(question, 7), product, link,
                            "added by topic finder " + datetime.date.today().isoformat()))
            added.append(question)
            mine += 1
            if mine >= PER_PRODUCT or len(added) >= MAX_NEW:
                break
    if added:
        log.warning("TOPIC FINDER added %d topics", len(added))
    return added
