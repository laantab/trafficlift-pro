"""Owner-only PDF Ideas: find problems people are asking about, keep a shortlist, make a PDF guide.

Find ideas runs a few live web searches for a topic and keeps the real questions
it finds, each with the pages that asked it. The interest score is worked out
here from that evidence (how many pages and sites ask it, whether people ask it
on forums, whether they sound stuck). It is an estimate of interest, never a
sales forecast. A guide is plain writing saved as title, subtitle and sections;
the PDF is laid out from it each time it is downloaded.
"""
from contextlib import closing
import datetime
import io
import json
import os
import re
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, ValidationError

from backend import growth_api, live_research
from backend import photo_video_api as studio

router = APIRouter()
TOPICS = ["Parenting", "Health and wellness", "Money and budgeting", "Home and organizing", "Cooking and food",
          "Pets", "School and learning", "Relationships", "Small business", "Retirement"]
SEARCHES = ["{} how do I get my reddit", "{} how do I stop my reddit", "{} what should I do when my quora",
            "{} why does my reddit", "{} how do I help my quora", "{} is it normal reddit", "{} how to deal with",
            "{} how can I advice forum"]
FORUMS = ("reddit.", "quora.", "facebook.", "mumsnet.", "stackexchange.", "forum")
STUCK = re.compile(r"\b(struggl\w*|help|can't|cannot|won't|worried|stuck|stop|fix|overwhelm\w*|afraid|tired of|no idea)\b", re.I)
# Only questions from someone who wants help with their own problem; "How many members does this group have?" is not one.
ASKS = re.compile(r"^(how (do|can|should|would) (i|you|we)|how to|what (should|do|can) (i|you|we)|"
                  r"why (does|is|do|are|won't|can't) (my|our)|should (i|we)|is it (normal|ok|okay|safe|bad)|"
                  r"can (i|we|my)|when should (i|we|my))\b", re.I)
JUNK = re.compile(r"reddit|quora|youtube|\br/|forum|anyone|this (post|page|site)|click|subscribe|sign up|log ?in", re.I)
FILLER = set("a an and are be can do does for from get how i in is it my of on or should that the this to what when "
             "where which who why will with would you your".split())
NOTE = "This guide shares general information. It is not medical, legal or financial advice."
STATUSES = ("new", "saved", "wanted", "ready")


def database():
    db = growth_api.database()
    db.execute("""CREATE TABLE IF NOT EXISTS pdf_ideas (id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT NOT NULL,
        problem TEXT NOT NULL, score INTEGER NOT NULL, sources TEXT NOT NULL, status TEXT NOT NULL, guide TEXT, made TEXT)""")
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


def words(question):
    found = re.findall(r"[a-z']{3,}|\d+", question.lower())
    return {word[:-1] if len(word) > 3 and word.endswith("s") else word for word in found if word not in FILLER}


def score(pages):
    """An estimate of interest from the evidence alone, 40 to 95."""
    sites = {site(page["url"]) for page in pages}
    text = " ".join(page["text"] for page in pages)
    points = 40 + 12 * min(len(pages) - 1, 3) + (8 if len(sites) > 1 else 0)
    points += 10 if any(mark in name for name in sites for mark in FORUMS) else 0
    points += 10 if STUCK.search(text) else 0
    return min(points, 95)


def find_ideas(topic):
    """Search the web for the topic and group the same question asked in different places."""
    groups = []
    for search in SEARCHES:
        for source in live_research.research(search.format(topic), max_results=8).research_sources:
            url = str(source.get("url") or "")
            if not url.startswith(("https://", "http://")):
                continue
            both = "%s\n%s" % (source.get("title") or "", source.get("snippet") or "")
            for question in questions(both):
                key = words(question)
                group = next((g for g in groups if len(key & g["key"]) / len(key | g["key"]) >= 0.5), None)
                if not group:
                    group = {"problem": question, "key": key, "pages": []}
                    groups.append(group)
                if all(page["url"] != url for page in group["pages"]):
                    group["pages"].append({"url": url, "text": both})
    ideas = [{"problem": g["problem"], "score": score(g["pages"]),
              "sources": [{"site": site(page["url"]), "url": page["url"]} for page in g["pages"][:5]]} for g in groups]
    return sorted(ideas, key=lambda idea: -idea["score"])[:20]


def overview(db):
    rows = []
    for row in db.execute("SELECT id, topic, problem, score, sources, status, guide FROM pdf_ideas ORDER BY score DESC, id"):
        idea = dict(row)
        idea["sources"] = json.loads(idea["sources"])
        guide = idea.pop("guide")
        idea["title"] = json.loads(guide)["title"] if guide else None
        rows.append(idea)
    return {"topics": TOPICS, "writer": bool(writer_key()),
            "ideas": [idea for idea in rows if idea["status"] == "new"],
            "saved": [idea for idea in rows if idea["status"] != "new"]}


def find(db, idea_id):
    row = db.execute("SELECT * FROM pdf_ideas WHERE id=?", (idea_id,)).fetchone()
    if not row:
        raise HTTPException(404, "That idea is not on the list any more.")
    return row


class Section(BaseModel):
    heading: str = Field(min_length=3, max_length=90)
    body: list[str] = Field(min_length=1, max_length=12)
    steps: list[str] = Field(default_factory=list, max_length=12)


class Guide(BaseModel):
    title: str = Field(min_length=8, max_length=70)
    subtitle: str = Field(min_length=8, max_length=140)
    sections: list[Section] = Field(min_length=3, max_length=14)


class Topic(BaseModel):
    topic: str = Field(min_length=2, max_length=60, pattern=r"^[\w '&,-]+$")


def writer_key():
    key = os.getenv("OPENAI_API_KEY", "").strip()
    return "" if key == "sk-REPLACE-ME" else key


def write_guide(problem):
    """Have the AI writer draft the guide. Raises ValueError when the draft is not usable."""
    from openai import OpenAI
    reply = OpenAI(api_key=writer_key(), timeout=90).chat.completions.create(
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


def pdf(guide):
    """Lay the guide out as a letter-size PDF: a green cover, contents, sections, page numbers."""
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import ListFlowable, ListItem, PageBreak, Paragraph, SimpleDocTemplate, Spacer

    green, ink = HexColor("#14513f"), HexColor("#1c302c")
    body = ParagraphStyle("body", fontName="Helvetica", fontSize=12, leading=18, textColor=ink, spaceAfter=10)
    head = ParagraphStyle("head", fontName="Helvetica-Bold", fontSize=20, leading=25, textColor=green, spaceBefore=22,
                          spaceAfter=12, keepWithNext=True)
    title = ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=36, leading=43, textColor=HexColor("#ffffff"), alignment=1)
    sub = ParagraphStyle("sub", fontName="Helvetica", fontSize=17, leading=24, textColor=HexColor("#f3dfa6"), alignment=1)
    small = ParagraphStyle("small", parent=body, fontSize=10, leading=14)

    def footer(canvas, doc):
        if doc.page == 1:
            canvas.setFillColor(green)
            canvas.rect(0, 0, letter[0], letter[1], stroke=0, fill=1)
        else:
            canvas.setFont("Helvetica-Bold", 10)
            canvas.setFillColor(ink)
            canvas.drawCentredString(letter[0] / 2, 0.55 * inch, str(doc.page))

    story = [Spacer(1, 2.4 * inch), Paragraph(escape(guide["title"]), title), Spacer(1, 0.35 * inch),
             Paragraph(escape(guide["subtitle"]), sub), PageBreak(), Paragraph("What is inside", head)]
    story += [Paragraph("%d. %s" % (n, escape(section["heading"])), body) for n, section in enumerate(guide["sections"], 1)]
    for n, section in enumerate(guide["sections"], 1):
        story += [PageBreak()] * (n == 1) + [Paragraph("%d. %s" % (n, escape(section["heading"])), head)]
        story += [Paragraph(escape(text), body) for text in section["body"]]
        if section.get("steps"):
            story.append(ListFlowable([ListItem(Paragraph(escape(step), body)) for step in section["steps"]],
                                      bulletType="1", bulletFontName="Helvetica-Bold", bulletFontSize=12, leftIndent=22))
    story += [Spacer(1, 0.4 * inch), Paragraph(NOTE, small)]
    out = io.BytesIO()
    SimpleDocTemplate(out, pagesize=letter, title=guide["title"], leftMargin=inch, rightMargin=inch,
                      topMargin=inch, bottomMargin=inch).build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()


@router.get("/pdf-ideas")
def page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "pdf-ideas.html",
                        headers={"Cache-Control": "no-store"})


@router.get("/api/v1/pdf-ideas")
def read(request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        return overview(db)


@router.post("/api/v1/pdf-ideas/find")
def find_new(payload: Topic, request: Request):
    studio.video_guard(request)
    topic = payload.topic.strip()
    ideas = find_ideas(topic)
    if not ideas:
        raise HTTPException(502, "The web search found no clear questions for that topic. Try another topic or try again in a minute.")
    with closing(database()) as db, db:
        kept = {row["problem"].lower() for row in db.execute("SELECT problem FROM pdf_ideas WHERE status!='new'")}
        db.execute("DELETE FROM pdf_ideas WHERE status='new'")
        for idea in ideas:
            if idea["problem"].lower() not in kept:
                db.execute("INSERT INTO pdf_ideas (topic, problem, score, sources, status, made) VALUES (?,?,?,?,'new',?)",
                           (topic, idea["problem"], idea["score"], json.dumps(idea["sources"]),
                            datetime.date.today().isoformat()))
        return overview(db)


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
            except Exception:
                raise HTTPException(502, "The writer did not finish the guide. Nothing was saved. Try again in a minute.")
        if payload is None:
            if row["status"] != "ready":
                db.execute("UPDATE pdf_ideas SET status='wanted' WHERE id=?", (idea_id,))
        else:
            db.execute("UPDATE pdf_ideas SET status='ready', guide=? WHERE id=?", (payload.model_dump_json(), idea_id))
        return overview(db)


@router.get("/api/v1/pdf-ideas/{idea_id}/guide.pdf")
def download(idea_id: int, request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        row = find(db, idea_id)
    if not row["guide"]:
        raise HTTPException(409, "That guide is not written yet.")
    guide = json.loads(row["guide"])
    name = re.sub(r"[^A-Za-z0-9]+", "-", guide["title"]).strip("-") or "guide"
    return Response(pdf(guide), media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="%s.pdf"' % name, "Cache-Control": "no-store"})
