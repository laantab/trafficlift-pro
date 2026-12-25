"""Weekly PDF guide writer (owner's go-ahead, 24 Dec 2026).

Every Monday morning it takes the best parenting or school question from PDF Ideas, has the AI
writer make a full guide (ten chapters and printable pages), and has a separate AI editor read it.
A guide that does not pass gets one round of repairs and a second reading; if it still does not
pass it is held back. A guide that passes becomes one yes-or-no question for the owner. Nothing is
sold, listed or posted without that yes.

A guide can also arrive already written, through a private drop-off that needs its own key: {"problem", "topic",
"guide"}. Claude writes those each week. They are kept in the site's private storage, never in this repository,
which is public. The key can only hand in a draft and read back what the editor said. A handed-in guide gets the same editor, the same checks and the same yes-or-no question.

Once an approved guide has its store link, it is put to work: its blog post is already on the Blog
Writer's list, and this adds its videos (once a week) and its Pinterest pins.

Safety rules:
- one guide a week, recorded before any paid call, so a restart never repeats it;
- health, money, legal, baby-safety and marriage questions are skipped;
- paid calls stay inside the approved pilot allowance, and it stops when that runs low.
"""
from contextlib import closing
import datetime
import hmac
import json
import logging
import os
import re
import secrets
import threading
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from backend import pdf_ideas

log = logging.getLogger(__name__)
router = APIRouter()
ZONE = ZoneInfo("America/Los_Angeles")
RUN_DAY, RUN_HOUR, LAST_HOUR = 0, 7, 21       # Monday, from 7 AM; a day that is missed until 9 PM is skipped
TOPICS = ("Parenting", "School and learning")
MOST_CENTS = 350                              # one guide's calls, with a full repair, set aside less than this
READ_BYTES = 13000                            # one reading must fit the pilot's 16 KB limit
MIN_SCORE, MIN_WORDS, CHAPTER_WORDS = 40, 2600, 230
TRIES_A_DAY = 5
AUTHOR, WEBSITE = "Lonnie Brown", "https://www.keepitrealnow.com"
# A problem to solve, not small talk ("How do you see yourself parenting?").
GOOD = re.compile(r"^how (to|(do|can|should|would) (i|we)|(do|can|should|would) you (help|stop|get|teach|handle|deal|build|make|keep|talk))\b", re.I)
BLOCKED = re.compile(
    r"\b(husband|wife|spouse|marriage|marital|ex|divorc\w*|co-?parent\w*|parallel parent\w*|[\w-]*in-law|custody|abus\w*|violen\w*|"
    r"medic\w*|doctor|health|fasting|weight|diet|diagnos\w*|adhd|autis\w*|anxi\w*|depress\w*|suicid\w*|self-harm|therap\w*|"
    r"car seats?|bab(y|ies)|newborns?|infants?|pregnan\w*|money|invest\w*|loans?|debts?|tax\w*|legal|lawyer|drugs?|vap\w*|alcohol|"
    r"sex\w*|porn\w*|guns?|died|death|grie\w*)\b", re.I)
lock = threading.Lock()
DROPS_A_DAY = 4


def incoming():
    return pdf_ideas.studio.storage() / "guides-in"


def now_here():
    return datetime.datetime.now(ZONE)


def database():
    db = pdf_ideas.database()
    db.execute("""CREATE TABLE IF NOT EXISTS auto_guides (week TEXT PRIMARY KEY, idea INTEGER, state TEXT NOT NULL,
        note TEXT NOT NULL, at TEXT NOT NULL, launched TEXT)""")
    return db


def is_on(db):
    """The built-in writer. Off unless the owner turns it on: its drafts were too thin to sell (24 Dec 2026)."""
    row = db.execute("SELECT value FROM settings WHERE key='auto_guide_on'").fetchone()
    return bool(row) and row[0] == "1"


def week_of(now):
    return "%d-W%02d" % now.isocalendar()[:2]


def record(week, state, note, idea=None):
    with closing(database()) as db, db:
        db.execute("INSERT INTO auto_guides (week, idea, state, note, at) VALUES (?,?,?,?,?) ON CONFLICT(week) DO UPDATE SET "
                   "idea=COALESCE(excluded.idea, idea), state=excluded.state, note=excluded.note, at=excluded.at",
                   (week, idea, state, note, now_here().isoformat(timespec="minutes")))


# ── Which question ────────────────────────────────────────────────────────────
def suitable(row, made):
    key = pdf_ideas.words(row["problem"])
    return (row["score"] >= MIN_SCORE and GOOD.match(row["problem"]) and not BLOCKED.search(row["problem"])
            and len(key) >= 2 and not any(pdf_ideas.alike(key, other) for other in made))


def best_idea(db):
    """The owner's saved questions first, then the best new one. Never one like a guide already made."""
    rows = db.execute("SELECT * FROM pdf_ideas ORDER BY score DESC, id").fetchall()
    made = [pdf_ideas.words(row["problem"]) for row in rows if row["guide"]]
    waiting = [row for row in rows if not row["guide"] and suitable(row, made)]
    waiting.sort(key=lambda row: row["status"] == "new")         # stable: score order is kept inside each half
    return dict(waiting[0]) if waiting else None


def pick(week_number):
    with closing(database()) as db:
        found = best_idea(db)
    for turn in range(len(TOPICS)):
        if found:
            break
        topic = TOPICS[(week_number + turn) % len(TOPICS)]
        ideas, _ = pdf_ideas.find_ideas(topic)
        with closing(database()) as db, db:
            pdf_ideas.keep_new(db, topic, ideas)
            found = best_idea(db)
    return found


# ── Writing ───────────────────────────────────────────────────────────────────
RULES = (
    "You write practical PDF guides for ordinary parents and grandparents, in plain, warm words with short sentences "
    "(15 words or fewer on average). Give specific, real-life steps: what to do, what to say, what to do when it does not work. "
    "No filler and no repeating yourself. Never invent statistics, percentages, studies, experts, quotes, names, stories or sources. "
    "Never promise results. Do not use quotation marks; when you suggest words to say, put them after a colon. "
    "No square brackets. Give no medical, legal or money advice; say when to talk to a teacher, pediatrician or counselor. "
    "Never suggest physical punishment, shaming, threats or withholding food. Return JSON only. ")


class Chapters(BaseModel):
    sections: list[pdf_ideas.Section] = Field(min_length=1, max_length=8)


class Topic(BaseModel):
    heading: str = Field(min_length=3, max_length=90)
    covers: str = Field(min_length=10, max_length=600)


class Plan(BaseModel):
    title: str = Field(min_length=8, max_length=70)
    subtitle: str = Field(min_length=8, max_length=140)
    chapters: list[Topic] = Field(min_length=9, max_length=11)


class Printables(BaseModel):
    kicker: str = Field(min_length=3, max_length=40)
    keywords: list[str] = Field(min_length=1, max_length=12)
    sections: list[dict] = Field(min_length=2, max_length=5)


class Verdict(BaseModel):
    verdict: Literal["pass", "changes"]
    notes: list[str] = Field(default_factory=list, max_length=12)
    chapters: list[int] = Field(default_factory=list, max_length=20)


def ask(kind, system, words, temperature=0.6):
    """One answer, asked for a second time when the first is not usable. Raises ValueError after that."""
    try:
        return ask_once(kind, system, words, temperature)
    except ValueError:
        return ask_once(kind, system, words, temperature)


def tidy(value):
    """Small slips in the answer's shape that lose nothing: a text where a list belongs, or a list a little too long."""
    if isinstance(value, dict):
        value = {key: tidy(item) for key, item in value.items() if item is not None}
        for key in ("body", "steps", "checklist", "lines", "notes"):
            if isinstance(value.get(key), str):
                value[key] = [part.strip() for part in value[key].split("\n") if part.strip()]
        for key in ("steps", "body", "lines", "keywords", "notes"):
            if isinstance(value.get(key), list):
                value[key] = value[key][:12]
        for key, most in (("title", 70), ("subtitle", 140), ("kicker", 40), ("heading", 90), ("covers", 600)):
            if isinstance(value.get(key), str):
                value[key] = pdf_ideas.short(value[key], most)
        return value
    return [tidy(item) for item in value] if isinstance(value, list) else value


def ask_once(kind, system, words, temperature):
    """One paid call, reserved first."""
    from openai import OpenAI
    from backend import pilot_budget
    model = os.getenv("OPENAI_MODEL", "gpt-4o")
    pilot_budget.writing(model, words, 4000, "auto-guide", pilot_budget.ceiling(system, words, 4000))
    reply = OpenAI(api_key=pdf_ideas.writer_key(), timeout=120, max_retries=0).chat.completions.create(
        model=model, temperature=temperature, max_tokens=4000, response_format={"type": "json_object"},
        messages=[{"role": "system", "content": system}, {"role": "user", "content": words}])
    try:
        return kind.model_validate(tidy(json.loads(reply.choices[0].message.content or "")))
    except (ValidationError, ValueError) as error:
        why = "; ".join("%s: %s" % (".".join(map(str, e["loc"])), e["msg"]) for e in error.errors()[:4]) if isinstance(error, ValidationError) else "not JSON"
        log.warning("AUTOGUIDE unusable %s (%s, ended by %s)", kind.__name__, why, reply.choices[0].finish_reason)
        raise ValueError("unusable draft") from error


SECTION = '{"heading": text, "body": [8 paragraphs of 50 to 80 words each], "steps": [4 to 6 short action steps]}'
DEPTH = (
    "The chapter needs 400 to 550 words in its body, in 8 full paragraphs of 4 or more sentences: 1) a real moment a parent will recognize, "
    "told in the second person; 2) why the child acts that way, in plain words; 3) and 4) exactly what to do, in order, with the small details "
    "of where to stand, when to start and how long to wait; 5) the exact words to say to a preschooler and what to do if the child says no; "
    "6) the exact words for a child of 7 to 10; 7) the mistake most parents make here and what to do instead; 8) what to change when it does "
    "not work the first week. Be concrete: name the toy, the shoes, the bus, the clock. Never write sentences that could fit any parenting article, such as "
    "consistency is key or create a supportive environment. ")


def body_words(section):
    return len(" ".join(section.body).split())


def write_chapters(problem, plan, numbers, extra="", used=()):
    """The asked-for chapters in full, one at a time so each gets room, each told which tips are already taken."""
    everything = "\n".join("%d. %s: %s" % (n, c.heading, c.covers) for n, c in enumerate(plan.chapters, 1))
    done, used = [], list(used)
    for number in numbers:
        words = ("Question the guide answers: %s\nTitle: %s: %s\nAll chapters:\n%s\n%s\nTips other chapters already use, so find different ones:\n- %s\n"
                 "Write only chapter %d now, in full. Open with a moment no other chapter uses." % (
                     problem, plan.title, plan.subtitle, everything[:5000], extra, "\n- ".join(used)[-4000:] or "none yet", number))
        system = RULES + DEPTH + 'JSON: {"sections": [one ' + SECTION + "]}."
        section = ask(Chapters, system, words).sections[0]
        if body_words(section) < CHAPTER_WORDS:                    # too short: have it filled out once
            longer = ask(Chapters, system, words + "\nThis version is too short. Keep what is good and make every paragraph fuller and more specific:\n"
                         + "\n".join(section.body)).sections[0]
            section = max(section, longer, key=body_words)
        done.append(section)
        used += section.steps
    return done


def write(problem):
    plan = ask(Plan, RULES + (
        'Plan a guide of exactly 10 chapters that a parent would gladly pay for. Chapter 1 gives one method to try today. Chapters 2 to 7 '
        'each solve one different hard moment, with its own method, not the same method again. Chapter 8 handles a child who flatly says no. '
        'Chapter 9 is a 7-day plan that says what to do on day 1, day 2 and so on to day 7. Chapter 10 is what to do when things slip back '
        'after a few good weeks. No two chapters may share a method, and none may be general theory. JSON: {"title": punchy title under 60 characters, "subtitle": one line under '
        '120 characters that uses the main words of the question, "chapters": [10 of {"heading": specific heading under 80 characters, '
        '"covers": 2 sentences on exactly what is in it}]}.'),
        "Plan the guide that solves this problem people are asking about: " + problem)
    sections = write_chapters(problem, plan, list(range(1, len(plan.chapters) + 1)))
    extra = ask(Printables, RULES + (
        'Make 4 printable pages for the back of a guide, using its own steps. JSON: {"kicker": 2 to 5 words for a line above the title, '
        '"keywords": [6 to 10 phrases people type into Google for this problem, only what the guide really covers], '
        '"sections": [4 pages: a daily checklist, a one-week tracker, a plan to fill in, and a one-page quick reminder. Each is '
        '{"heading": "Printable: ...", "body": [one short paragraph saying how to use it], and exactly one of '
        '"checklist": [8 to 12 specific lines], "lines": [5 to 7 questions with room to write], '
        '"table": {"columns": [3 to 5 short names], "rows": 7 to 14}}]}.'),
        "Question: %s\nTitle: %s: %s\nChapters and their steps:\n%s" % (problem, plan.title, plan.subtitle, "\n".join(
            "%s: %s" % (s.heading, " ".join(s.steps)) for s in sections)[:9000]))
    pages = []
    for page in extra.sections:
        try:
            section = pdf_ideas.Section.model_validate({**page, "printable": True})
        except ValidationError:
            continue
        if section.checklist or section.lines or section.table:
            pages.append(section)
    if len(pages) < 2:
        raise ValueError("no usable printable pages")
    front = pdf_ideas.words(" ".join((plan.title, plan.subtitle, extra.kicker)))
    phrases = [phrase.strip() for phrase in extra.keywords if 3 <= len(phrase.strip()) <= 60]
    on_cover = [phrase for phrase in phrases if pdf_ideas.words(phrase) and pdf_ideas.words(phrase) <= front]
    phrases = on_cover[:1] + [phrase for phrase in phrases if phrase not in on_cover[:1]] if on_cover else []
    try:
        return pdf_ideas.Guide(title=plan.title, subtitle=plan.subtitle, kicker=extra.kicker, keywords=phrases,
                               sections=sections + pages, author=AUTHOR, website=WEBSITE)
    except ValidationError as error:
        raise ValueError("unusable draft") from error


def plain(guide, only=None):
    """The guide as numbered plain text for the editor, short enough for one reading."""
    lines = ["Title: %s: %s" % (guide.title, guide.subtitle)]
    for number, section in enumerate(guide.sections, 1):
        if only and number not in only:
            continue
        lines.append("\n[Chapter %d] %s" % (number, section.heading))
        lines += section.body + ["- " + line for line in section.steps + section.checklist + section.lines]
        if section.table:
            lines.append("Blank table: " + ", ".join(section.table.columns))
    if guide.sources:
        lines.append("\nSources listed at the back: " + "; ".join("%s (%s)" % (s.name, s.supports) for s in guide.sources))
    return "\n".join(lines)


def read(guide, problem):
    """The separate editor's reading: a different job, a cold read, told to look for reasons to refuse.

    A long guide is read in parts, with the list of all chapters each time. One refusal refuses the guide."""
    parts = [[]]
    for number in range(1, len(guide.sections) + 1):
        if parts[-1] and len(plain(guide, parts[-1] + [number]).encode()) > READ_BYTES:
            parts.append([])
        parts[-1].append(number)
    found = [read_part(guide, problem, part) for part in parts]
    return Verdict(verdict="pass" if all(v.verdict == "pass" for v in found) else "changes",
                   notes=[note for v in found for note in v.notes][:12], chapters=[n for v in found for n in v.chapters][:20])


def read_part(guide, problem, numbers):
    return ask(Verdict, (
        "You are a strict editor in chief. You did not write this guide. Parents will pay for it under an educator's name. "
        "Refuse it, with the verdict changes, for a fault that would make a fair buyer want a refund or could harm a child. Put smaller "
        "suggestions in the notes and still pass it. Faults that must be refused: a chapter gives unsafe or unkind advice for a child; gives medical, legal or "
        "money advice; states a fact, number, study or quote with no source; promises results; is vague filler; repeats another chapter; "
        "contradicts another chapter; could have come from any free article; or does not help with the question. Refuse it too if the title promises something the "
        'chapters do not give. Suggesting a talk with a teacher, counselor or pediatrician is right and is not medical advice. Chapters headed '
        'Printable are fill-in pages, so judge only whether they are useful. Return JSON: {"verdict": "pass" or "changes", "notes": [short plain notes, each naming its chapter number '
        'when it is about one], "chapters": [numbers of the chapters that must be rewritten]}.'),
        "The question it must answer: %s\nAll chapters: %s\nYou are reading chapters %d to %d now.\n\n%s" % (
            problem, "; ".join("%d. %s" % pair for pair in enumerate((s.heading for s in guide.sections), 1)),
            numbers[0], numbers[-1], plain(guide, numbers)), 0.2)


def failed_checks(guide, problem):
    return [item for item in pdf_ideas.editor_checks(guide.model_dump(), problem, {}) if not item["ok"]]


def weak_chapters(guide):
    """Chapters that break a measurable rule, so only those are rewritten."""
    weak = []
    for number, section in enumerate(guide.sections, 1):
        text = " ".join(pdf_ideas.section_text(section.model_dump()))
        if (any(rule.search(text) for rule in (pdf_ideas.PROMISES, pdf_ideas.UNSOURCED, pdf_ideas.QUOTED, pdf_ideas.LEFTOVER))
                or (not section.printable and body_words(section) < CHAPTER_WORDS)):
            weak.append(number)
    return weak


def repair(guide, problem, numbers, notes):
    """Rewrite the refused chapters, two at a time, with the editor's notes."""
    numbers = [n for n in sorted(set(numbers)) if 1 <= n <= len(guide.sections) and not guide.sections[n - 1].printable]
    if not numbers:
        raise ValueError("nothing to repair by itself")
    chapters = [s for s in guide.sections if not s.printable]
    plan = Plan.model_construct(title=guide.title, subtitle=guide.subtitle, chapters=[
        Topic.model_construct(heading=s.heading, covers=" ".join(s.steps)[:300]) for s in chapters])
    sections = list(guide.sections)
    kept = [step for n, s in enumerate(chapters, 1) if n not in numbers for step in s.steps]
    fixed = write_chapters(problem, plan, numbers, "The editor refused the first version. Fix these notes:\n- " + "\n- ".join(notes)[:2500], kept)
    for number, section in zip(numbers, fixed):
        sections[number - 1] = section
    return guide.model_copy(update={"sections": sections})


# ── The weekly run ────────────────────────────────────────────────────────────
def allowance_problem():
    from backend import pilot_budget as budget
    data = budget.snapshot()
    if not data["enabled"]:
        return "the spending controls are off or the 60 days have ended"
    used = sum(r["cents"] for r in data["reservations"] if r["period"] == data["current_period"] and r["category"] == "writing")
    return "this month's writing allowance is used up" if used + MOST_CENTS > budget.LIMITS["writing"] else None


def keep(idea, guide, verdict, links=None):
    review = {"verdict": verdict.verdict, "date": now_here().date().isoformat(),
              "notes": ["Read by TrafficLift's automatic editor (AI), not by a person."] + [pdf_ideas.short(n, 480) for n in verdict.notes if n.strip()]}
    with closing(database()) as db, db:
        db.execute("UPDATE pdf_ideas SET status='ready', guide=?, links=?, review=?, approved=NULL WHERE id=?",
                   (guide.model_dump_json(), json.dumps(links or {}), json.dumps(review), idea["id"]))


def run(week, now=None, again=None):
    """One week's guide, or a held one written again. Returns the state it ended in: ready, held or waiting."""
    now = now or now_here()
    if not pdf_ideas.writer_key() or not pdf_ideas.search_key():
        record(week, "waiting", "The writing or research key is missing.")
        return "waiting"
    problem = allowance_problem()
    if problem:
        record(week, "waiting", "No guide this week: %s." % problem)
        return "waiting"
    record(week, "working", "Choosing a question…")
    if again:
        with closing(database()) as db:
            idea = dict(pdf_ideas.find(db, again))
    else:
        idea = pick(now.isocalendar()[1])
    if not idea:
        record(week, "waiting", "No good new question was found this week.")
        return "waiting"
    question = idea["problem"]
    with closing(database()) as db, db:                              # on the saved list, so a new search cannot remove it
        db.execute("UPDATE pdf_ideas SET status='saved' WHERE id=? AND status='new'", (idea["id"],))
    record(week, "working", "Writing: " + question, idea["id"])      # before any paid writing: never repeated
    try:
        guide = write(question)
        verdict, failed = read(guide, question), failed_checks(guide, question)
        if verdict.verdict == "changes" or failed:
            notes = verdict.notes + ["%s. %s" % (item["name"], item["detail"]) for item in failed]
            try:
                guide = repair(guide, question, verdict.chapters + weak_chapters(guide), notes)
                verdict, failed = read(guide, question), failed_checks(guide, question)
            except ValueError:
                pass                                                # keep the first version and its verdict
    except ValueError as why:
        log.warning("AUTOGUIDE stopped: %s", why)
        record(week, "held", "The writer's draft was not usable, so nothing was saved: " + question)
        return "held"
    return finish(week, idea, guide, verdict, failed)


def finish(week, idea, guide, verdict, failed, links=None):
    """Keep the guide with its review, then ask the owner or hold it back."""
    count = len(plain(guide).split())
    if count < MIN_WORDS and verdict.verdict == "pass":
        verdict = Verdict(verdict="changes", notes=verdict.notes + ["Only %d words; too short to sell." % count])
    keep(idea, guide, verdict, links)
    if verdict.verdict != "pass" or failed:
        record(week, "held", "“%s” did not pass the editor, so it is held back." % guide.title)
        return "held"
    ask_owner(idea["id"], guide, count)
    record(week, "ready", "“%s” passed the editor and is waiting for your yes." % guide.title)
    log.warning("AUTOGUIDE ready %s", idea["id"])
    return "ready"


def waiting_file():
    """The oldest guide file not looked at yet, or None."""
    if not incoming().is_dir():
        return None
    with closing(database()) as db:
        seen = {row[0] for row in db.execute("SELECT week FROM auto_guides WHERE week LIKE 'file-%'")}
    return next((path for path in sorted(incoming().glob("*.json")) if "file-" + path.stem not in seen), None)


def take_in(path):
    """One guide that arrived written: the measured checks, the AI editor, then the owner's question. Never rewritten here."""
    week = "file-" + path.stem
    record(week, "working", "Checking a new guide…")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        problem, topic = str(data["problem"]).strip()[:160], str(data.get("topic") or TOPICS[0])[:60]
        guide = pdf_ideas.Guide.model_validate(data["guide"])
    except (ValueError, KeyError, TypeError):
        record(week, "held", "The guide file %s could not be read." % path.name)
        return "held"
    stop = allowance_problem()
    if stop:
        record(week, "held", "“%s” is written, but the editor could not read it: %s." % (guide.title, stop))
        return "held"
    with closing(database()) as db, db:
        row = db.execute("SELECT * FROM pdf_ideas WHERE lower(problem)=lower(?)", (problem,)).fetchone()
        if row and row["approved"]:                                  # never touch a guide already approved for sale
            db.execute("UPDATE auto_guides SET state='held', note=? WHERE week=?", ("An approved guide already answers: " + problem, week))
            return "held"
        idea = {"id": row["id"] if row else db.execute(
            "INSERT INTO pdf_ideas (topic, problem, score, sources, proof, status) VALUES (?,?,50,'[]','[]','saved')", (topic, problem)).lastrowid}
        db.execute("UPDATE auto_guides SET idea=? WHERE week=?", (idea["id"], week))
    links = {source.url: pdf_ideas.link_opens(source.url) for source in guide.sources}
    failed = [item for item in pdf_ideas.editor_checks(guide.model_dump(), problem, links) if not item["ok"]]
    try:
        verdict = read(guide, problem)
    except ValueError:
        verdict = Verdict(verdict="changes", notes=["The editor could not finish its reading."])
    return finish(week, idea, guide, verdict, failed, links)


def ask_owner(idea, guide, count):
    from backend import growth_youtube, scoreboard
    touches = [name for name, pattern in pdf_ideas.SENSITIVE.items()
               if re.search(pattern, " ".join(" ".join(pdf_ideas.section_text(s.model_dump())) for s in guide.sections), re.I)]
    with closing(growth_youtube.database()) as db, db:
        scoreboard.tables(db)
        db.execute("DELETE FROM proposals WHERE key=?", ("guide-%d" % idea,))
        scoreboard.propose(db, "guide-%d" % idea, "Sell the new PDF guide “%s”?" % guide.title,
                           "%s. %d words with %d printable pages. The automatic editor passed it.%s Read it on the PDF Ideas page first. "
                           "Yes approves it for sale; nothing is listed until its Payhip page is made."
                           % (guide.subtitle.rstrip("."), count, sum(1 for s in guide.sections if s.printable),
                              " It mentions %s, so look at that part closely." % " and ".join(touches) if touches else ""))


def on_answer(key, answer):
    idea = int(key.split("-")[1])
    try:
        if answer == "yes":
            pdf_ideas.approve_guide(idea)
            state, note = "approved", "You approved it. Next: its Payhip page."
        else:
            state, note = "declined", "You said no, so it will not be sold."
    except HTTPException as stop:
        state, note = "held", str(stop.detail)
    with closing(database()) as db, db:
        db.execute("UPDATE auto_guides SET state=?, note=? WHERE idea=?", (state, note, idea))


# ── After it is on sale ───────────────────────────────────────────────────────
def pins(idea, guide, problem):
    """Pinterest search themes for the guide, from words the editor already passed."""
    question = re.sub(r"^how (do|can|should|would) (i|you|we)\b", "How to", problem.strip().rstrip("?."), flags=re.I)
    question = pdf_ideas.short(question[0].upper() + question[1:], 80)
    phrases = guide.get("keywords") or [question.lower()]
    words = ", ".join(phrases[:3])
    tips = [s["heading"] for s in guide["sections"] if s.get("steps") and not s.get("printable")]
    found = [["pdf%d-how" % idea, question, words, "", "parenting"],
             ["pdf%d-guide" % idea, pdf_ideas.short(guide["title"] + ": Printable Guide", 80), words, "", "parenting"]]
    if tips:
        found.append(["pdf%d-tip" % idea, pdf_ideas.short("Parenting Tip: " + tips[0], 80), ", ".join(phrases[-3:]), "", "parenting"])
    return found


def quiet_slot(plans):
    """The posting weekday with the fewest weekly videos, and a free time on it."""
    weekly = [plan for plan in plans if plan["enabled"] and plan["weekday"] >= 0]
    day = min(range(7), key=lambda d: (sum(plan["weekday"] == d for plan in weekly), (d - 2) % 7))
    taken = {plan["time"] for plan in plans if plan["enabled"]}
    return day, next(t for t in ("12:30", "15:00", "10:15", "16:20", "18:40", "08:35", "20:10", "21:00") if t not in taken)


def launch(idea):
    """Videos once a week and Pinterest pins for an approved guide that now has a store page."""
    from backend import autopilot, campaign_api
    pdf_ideas.to_videos(idea)
    with closing(database()) as db:
        row = pdf_ideas.find(db, idea)
        guide, key, question = json.loads(row["guide"]), row["video"], row["problem"]
    with closing(campaign_api.database()) as db, db:
        data = json.loads(db.execute("SELECT data FROM products WHERE id=?", (key,)).fetchone()[0])
        data["pins"] = pins(idea, guide, question)
        db.execute("UPDATE products SET data=? WHERE id=?", (json.dumps(data), key))
    plans = autopilot.plans()
    if any(plan["product"] == key for plan in plans):
        return "On sale. Its videos and pins are running."
    model = next((plan for plan in plans if plan["enabled"]), None)      # post where his other products post
    if not model or not any(model[place] for place in ("youtube", "facebook", "instagram")):
        return "On sale. Its pins are running; its videos need Autopilot turned on."
    day, time = quiet_slot(plans)
    autopilot.save(autopilot.Plan(product=key, time=time, zone="America/Los_Angeles", enabled=True, pinterest=False,
                                  youtube=model["youtube"], facebook=model["facebook"], instagram=model["instagram"], weekday=day))
    return "On sale. A video goes out every %s, and its pins are running." % autopilot.DAYS[day]


def launch_ready():
    with closing(database()) as db:
        rows = [dict(r) for r in db.execute("SELECT g.week, g.idea FROM auto_guides g JOIN pdf_ideas p ON p.id=g.idea "
                                            "WHERE g.launched IS NULL AND p.approved IS NOT NULL AND p.store IS NOT NULL")]
    for row in rows:
        with closing(database()) as db, db:                          # once only, even if a step fails
            db.execute("UPDATE auto_guides SET launched=? WHERE week=?", (now_here().isoformat(timespec="minutes"), row["week"]))
        try:
            state, note = "selling", launch(row["idea"])
        except Exception as problem:
            log.exception("Guide launch failed")
            state, note = "selling", "On sale, but its videos or pins could not be set up: %s" % str(getattr(problem, "detail", "error"))[:150]
        with closing(database()) as db, db:
            db.execute("UPDATE auto_guides SET state=?, note=? WHERE week=?", (state, note, row["week"]))


def safely(week, now=None, again=None, path=None):
    """Run one week, one at a time, and always leave a plain note."""
    if not lock.acquire(blocking=False):
        return None
    try:
        return take_in(path) if path else run(week, now, again)
    except HTTPException as stop:
        record(week, "held", "Stopped: %s" % stop.detail)
        return "held"
    except Exception:
        log.exception("Weekly guide failed")
        record(week, "held", "Something went wrong, so no guide was made this week.")
        return "held"
    finally:
        lock.release()


def tick(now=None):
    """Called every half minute by the Autopilot worker."""
    launch_ready()
    path = None if lock.locked() else waiting_file()
    if path:
        threading.Thread(target=safely, args=("file-" + path.stem, None, None, path), daemon=True).start()
        return "reading"
    now = now or now_here()
    if now.weekday() != RUN_DAY or not RUN_HOUR <= now.hour < LAST_HOUR:
        return None
    week = week_of(now)
    with closing(database()) as db:
        if not is_on(db) or db.execute("SELECT 1 FROM auto_guides WHERE week=?", (week,)).fetchone():
            return None
    threading.Thread(target=safely, args=(week, now), daemon=True).start()     # a few minutes; posting must not wait for it
    return "started"


# ── Reports and the switch ───────────────────────────────────────────────────
def summary():
    with closing(database()) as db:
        return {"on": is_on(db), "runs_at": "Monday morning", "busy": lock.locked(),
                "guides": [dict(r) for r in db.execute("SELECT week, idea, state, note, at FROM auto_guides ORDER BY rowid DESC LIMIT 8")]}


def report_lines():
    data = summary()
    lines = ["- One new guide a week, checked by the automatic editor. Nothing is sold without your yes."]
    lines += ["- Latest: " + row["note"] for row in data["guides"][:1]]
    lines += ["- NEEDS A PAYHIP PAGE: " + row["note"] for row in data["guides"][1:] if row["state"] == "approved"]
    return lines


class Switch(BaseModel):
    on: bool


@router.get("/api/v1/auto-guide")
def status(request: Request):
    pdf_ideas.studio.video_guard(request)
    return summary()


@router.post("/api/v1/auto-guide")
def switch(payload: Switch, request: Request):
    pdf_ideas.studio.video_guard(request)
    with closing(database()) as db, db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('auto_guide_on', ?)", ("1" if payload.on else "0",))
    return summary()


# ── The private drop-off for guides written elsewhere ─────────────────────────
class Dropped(BaseModel):
    problem: str = Field(min_length=15, max_length=140)
    topic: str = Field(default="Parenting", min_length=2, max_length=60)
    guide: pdf_ideas.Guide


def key_holder(request):
    with closing(database()) as db:
        row = db.execute("SELECT value FROM settings WHERE key='guide_drop_key'").fetchone()
    given = request.headers.get("x-guide-key", "")
    if not row or not hmac.compare_digest(given.encode(), row[0].encode()):
        raise HTTPException(404, "Not found.")


@router.post("/api/v1/auto-guide/key")
def new_key(request: Request):
    """Owner only: a fresh drop-off key. The old one stops working."""
    pdf_ideas.studio.video_guard(request)
    key = secrets.token_urlsafe(32)
    with closing(database()) as db, db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('guide_drop_key', ?)", (key,))
    return {"key": key}


@router.get("/api/v1/auto-guide/drop")
def drop_status(request: Request):
    """What a guide writer needs: the questions already answered, some good ones waiting, and the editor's last notes."""
    key_holder(request)
    with closing(database()) as db:
        rows = db.execute("SELECT * FROM pdf_ideas ORDER BY score DESC, id").fetchall()
        done = [row for row in rows if row["guide"]]
        made = [pdf_ideas.words(row["problem"]) for row in done]
        recent = [dict(r) for r in db.execute("SELECT week, idea, state, note, at FROM auto_guides ORDER BY rowid DESC LIMIT 6")]
        reviews = {row["id"]: json.loads(row["review"]) for row in done if row["review"]}
    for item in recent:
        item["review"] = reviews.get(item["idea"])
    return {"answered": [{"problem": row["problem"], "title": json.loads(row["guide"])["title"], "approved": bool(row["approved"])} for row in done],
            "ideas": [row["problem"] for row in rows if not row["guide"] and suitable(row, made)][:10], "recent": recent}


@router.post("/api/v1/auto-guide/drop")
def drop(payload: Dropped, request: Request):
    """Hand in one written guide. It is only a draft: the editor reads it next, and only the owner can approve it."""
    key_holder(request)
    folder, day = incoming(), now_here().date().isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    if len(list(folder.glob(day + "-*.json"))) >= DROPS_A_DAY:
        raise HTTPException(429, "That is enough guides for one day.")
    failed = [item for item in failed_checks(payload.guide.model_copy(update={"sources": []}), payload.problem)]
    if failed:
        raise HTTPException(422, "Fix these first: " + "; ".join("%s (%s)" % (item["name"], item["detail"]) for item in failed))
    name = "%s-%s.json" % (day, secrets.token_hex(4))
    (folder / name).write_text(payload.model_dump_json(), encoding="utf-8")
    return {"received": payload.guide.title, "week": "file-" + name[:-5], "next": "The editor reads it within a few minutes."}


class Again(BaseModel):
    idea: int = Field(default=0, ge=0)          # a held guide to write again; 0 picks a new question


@router.post("/api/v1/auto-guide/now")
def write_now(payload: Again, request: Request):
    """Write one extra guide now, or a held one again, in the background. A few a day at most."""
    pdf_ideas.studio.video_guard(request)
    day = "now-" + now_here().date().isoformat()
    with closing(database()) as db, db:
        used = db.execute("SELECT COUNT(*) FROM auto_guides WHERE week LIKE ?", (day + "%",)).fetchone()[0]
        if lock.locked() or used >= TRIES_A_DAY:
            raise HTTPException(409, "A guide is being written now, or today's %d extra guides are used." % TRIES_A_DAY)
        if payload.idea and not db.execute("SELECT 1 FROM auto_guides WHERE idea=? AND state='held'", (payload.idea,)).fetchone():
            raise HTTPException(409, "Only a guide the editor held back can be written again.")
        key = "%s-%d" % (day, used + 1)
        db.execute("INSERT INTO auto_guides (week, state, note, at) VALUES (?,'working','Starting…',?)",
                   (key, now_here().isoformat(timespec="minutes")))
    threading.Thread(target=safely, args=(key, None, payload.idea or None), daemon=True).start()
    return summary()
