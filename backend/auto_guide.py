"""Weekly PDF guide writer (owner's go-ahead, 24 Dec 2026).

Every Monday morning it takes the best parenting or school question from PDF Ideas, has the AI
writer make a full guide (ten chapters and printable pages), and has a separate AI editor read it.
A guide that does not pass gets one round of repairs and a second reading; if it still does not
pass it is held back. A guide that passes becomes one yes-or-no question for the owner. Nothing is
sold, listed or posted without that yes.

Once an approved guide has its store link, it is put to work: its blog post is already on the Blog
Writer's list, and this adds its videos (once a week) and its Pinterest pins.

Safety rules:
- one guide a week, recorded before any paid call, so a restart never repeats it;
- health, money, legal, baby-safety and marriage questions are skipped;
- paid calls stay inside the approved pilot allowance, and it stops when that runs low.
"""
from contextlib import closing
import datetime
import json
import logging
import os
import re
import threading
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
CALL_CENTS = 25                               # set aside for each call; the true ceiling is under 15 cents
MOST_CALLS = 8                                # three to write, two to read, one repair, two to read again
READ_BYTES = 13000                            # one reading must fit the pilot's 16 KB limit
MIN_SCORE, MIN_WORDS = 40, 1800
AUTHOR, WEBSITE = "Lonnie Brown", "https://www.keepitrealnow.com"
# A problem to solve, not small talk ("How do you see yourself parenting?").
GOOD = re.compile(r"^how (to|(do|can|should|would) (i|we)|(do|can|should|would) you (help|stop|get|teach|handle|deal|build|make|keep|talk))\b", re.I)
BLOCKED = re.compile(
    r"\b(husband|wife|spouse|marriage|marital|ex|divorc\w*|co-?parent\w*|parallel parent\w*|[\w-]*in-law|custody|abus\w*|violen\w*|"
    r"medic\w*|doctor|health|fasting|weight|diet|diagnos\w*|adhd|autis\w*|anxi\w*|depress\w*|suicid\w*|self-harm|therap\w*|"
    r"car seats?|bab(y|ies)|newborns?|infants?|pregnan\w*|money|invest\w*|loans?|debts?|tax\w*|legal|lawyer|drugs?|vap\w*|alcohol|"
    r"sex\w*|porn\w*|guns?|died|death|grie\w*)\b", re.I)
lock = threading.Lock()


def now_here():
    return datetime.datetime.now(ZONE)


def database():
    db = pdf_ideas.database()
    db.execute("""CREATE TABLE IF NOT EXISTS auto_guides (week TEXT PRIMARY KEY, idea INTEGER, state TEXT NOT NULL,
        note TEXT NOT NULL, at TEXT NOT NULL, launched TEXT)""")
    return db


def is_on(db):
    row = db.execute("SELECT value FROM settings WHERE key='auto_guide_on'").fetchone()
    return not row or row[0] != "0"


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


class Opening(Chapters):
    title: str = Field(min_length=8, max_length=70)
    subtitle: str = Field(min_length=8, max_length=140)
    outline: list[str] = Field(min_length=8, max_length=12)


class Printables(BaseModel):
    kicker: str = Field(min_length=3, max_length=40)
    keywords: list[str] = Field(min_length=1, max_length=12)
    sections: list[dict] = Field(min_length=2, max_length=5)


class Verdict(BaseModel):
    verdict: Literal["pass", "changes"]
    notes: list[str] = Field(default_factory=list, max_length=12)
    chapters: list[int] = Field(default_factory=list, max_length=20)


def ask(kind, system, words, temperature=0.6):
    """One paid call, reserved first. Raises ValueError when the answer is not usable."""
    from openai import OpenAI
    from backend import pilot_budget
    model = os.getenv("OPENAI_MODEL", "gpt-4o")
    pilot_budget.writing(model, words, 4000, "auto-guide", CALL_CENTS)
    reply = OpenAI(api_key=pdf_ideas.writer_key(), timeout=120, max_retries=0).chat.completions.create(
        model=model, temperature=temperature, max_tokens=4000, response_format={"type": "json_object"},
        messages=[{"role": "system", "content": system}, {"role": "user", "content": words}])
    try:
        return kind.model_validate_json(reply.choices[0].message.content or "")
    except ValidationError as error:
        raise ValueError("unusable draft") from error


SECTION = '{"heading": text, "body": [3 to 4 paragraphs of 50 to 80 words], "steps": [3 to 6 short action steps]}'


def write(problem):
    opening = ask(Opening, RULES + (
        'Plan a guide of exactly 10 chapters and write chapters 1 to 5 in full. JSON: {"title": punchy title under 60 characters, '
        '"subtitle": one line under 120 characters that uses the main words of the question, "outline": [the 10 chapter headings], '
        '"sections": [chapters 1 to 5, each ' + SECTION + "]}."),
        "Write the guide that solves this problem people are asking about: " + problem)
    rest = ask(Chapters, RULES + 'Finish a guide. Write chapters 6 to 10 in full. JSON: {"sections": [each ' + SECTION + "]}.",
               "Question: %s\nTitle: %s: %s\nThe 10 chapters:\n%s\nChapters 1 to 5 are written. Write chapters 6 to 10 and do not repeat them."
               % (problem, opening.title, opening.subtitle, "\n".join("%d. %s" % pair for pair in enumerate(opening.outline, 1))))
    extra = ask(Printables, RULES + (
        'Make 4 printable pages for the back of a guide. JSON: {"kicker": 2 to 5 words for a line above the title, '
        '"keywords": [6 to 10 phrases people type into Google for this problem, only what the guide really covers], '
        '"sections": [4 pages: a daily checklist, a one-week tracker, a plan to fill in, and a one-page quick reminder. Each is '
        '{"heading": "Printable: ...", "body": [one short paragraph saying how to use it], and exactly one of '
        '"checklist": [8 to 12 lines], "lines": [5 to 7 questions with room to write], '
        '"table": {"columns": [3 to 5 short names], "rows": 7 to 14}}]}.'),
        "Question: %s\nTitle: %s: %s\nChapters:\n%s" % (problem, opening.title, opening.subtitle, "\n".join(opening.outline)))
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
    front = pdf_ideas.words(" ".join((opening.title, opening.subtitle, extra.kicker)))
    phrases = [phrase.strip() for phrase in extra.keywords if 3 <= len(phrase.strip()) <= 60]
    on_cover = [phrase for phrase in phrases if pdf_ideas.words(phrase) and pdf_ideas.words(phrase) <= front]
    phrases = on_cover[:1] + [phrase for phrase in phrases if phrase not in on_cover[:1]] if on_cover else []
    try:
        return pdf_ideas.Guide(title=opening.title, subtitle=opening.subtitle, kicker=extra.kicker, keywords=phrases,
                               sections=opening.sections + rest.sections + pages, author=AUTHOR, website=WEBSITE)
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
        "Look for reasons to refuse it. Ask for changes if any chapter: is unsafe or unkind advice for a child; gives medical, legal or "
        "money advice; states a fact, number, study or quote with no source; promises results; is vague filler; repeats another chapter; "
        "contradicts another chapter; or does not help with the question. Also ask for changes if the title promises something the "
        'chapters do not give. Return JSON: {"verdict": "pass" or "changes", "notes": [short plain notes, each naming its chapter number '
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
                or (not section.printable and len(" ".join(section.body + section.steps).split()) < 40)):
            weak.append(number)
    return weak


def repair(guide, problem, numbers, notes):
    numbers = [n for n in sorted(set(numbers)) if 1 <= n <= len(guide.sections) and not guide.sections[n - 1].printable][:5]
    if not numbers:
        raise ValueError("nothing to repair by itself")
    fixed = ask(Chapters, RULES + "Rewrite only the chapters you are given, fixing every note. Keep their order and number. "
                'JSON: {"sections": [each ' + SECTION + "]}.",
                "Question: %s\nNotes from the editor:\n- %s\n\n%s" % (problem, "\n- ".join(notes), plain(guide, numbers)))
    if len(fixed.sections) != len(numbers):
        raise ValueError("the repair came back incomplete")
    sections = list(guide.sections)
    for number, section in zip(numbers, fixed.sections):
        sections[number - 1] = section
    return guide.model_copy(update={"sections": sections})


# ── The weekly run ────────────────────────────────────────────────────────────
def allowance_problem():
    from backend import pilot_budget as budget
    data = budget.snapshot()
    if not data["enabled"]:
        return "the spending controls are off or the 60 days have ended"
    used = sum(r["cents"] for r in data["reservations"] if r["period"] == data["current_period"] and r["category"] == "writing")
    return "this month's writing allowance is used up" if used + CALL_CENTS * MOST_CALLS > budget.LIMITS["writing"] else None


def keep(idea, guide, verdict):
    review = {"verdict": verdict.verdict, "date": now_here().date().isoformat(),
              "notes": ["Read by TrafficLift's automatic editor (AI), not by a person."] + [pdf_ideas.short(n, 480) for n in verdict.notes if n.strip()]}
    with closing(database()) as db, db:
        db.execute("UPDATE pdf_ideas SET status='ready', guide=?, links='{}', review=?, approved=NULL WHERE id=?",
                   (guide.model_dump_json(), json.dumps(review), idea["id"]))


def run(week, now=None):
    """One week's guide. Returns the state it ended in: ready, held or waiting."""
    now = now or now_here()
    if not pdf_ideas.writer_key() or not pdf_ideas.search_key():
        record(week, "waiting", "The writing or research key is missing.")
        return "waiting"
    problem = allowance_problem()
    if problem:
        record(week, "waiting", "No guide this week: %s." % problem)
        return "waiting"
    record(week, "working", "Choosing a question…")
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
    except ValueError:
        record(week, "held", "The writer's draft was not usable, so nothing was saved: " + question)
        return "held"
    count = len(plain(guide).split())
    if count < MIN_WORDS and verdict.verdict == "pass":
        verdict = Verdict(verdict="changes", notes=verdict.notes + ["Only %d words; too short to sell." % count])
    keep(idea, guide, verdict)
    if verdict.verdict != "pass" or failed:
        record(week, "held", "“%s” did not pass the editor, so it is held back." % guide.title)
        return "held"
    ask_owner(idea["id"], guide, count)
    record(week, "ready", "“%s” passed the editor and is waiting for your yes." % guide.title)
    log.warning("AUTOGUIDE ready %s", idea["id"])
    return "ready"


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


def safely(week, now=None):
    """Run one week, one at a time, and always leave a plain note."""
    if not lock.acquire(blocking=False):
        return None
    try:
        return run(week, now)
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
        return {"on": is_on(db), "runs_at": "Monday 7 AM Pacific", "busy": lock.locked(),
                "guides": [dict(r) for r in db.execute("SELECT week, idea, state, note, at FROM auto_guides ORDER BY at DESC LIMIT 8")]}


def report_lines():
    data = summary()
    lines = ["- %s. Writes one guide every Monday." % ("ON" if data["on"] else "OFF")]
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


@router.post("/api/v1/auto-guide/now")
def write_now(request: Request):
    """Write one extra guide now, in the background. At most one a day."""
    pdf_ideas.studio.video_guard(request)
    key = "now-" + now_here().date().isoformat()
    with closing(database()) as db, db:
        if lock.locked() or db.execute("SELECT 1 FROM auto_guides WHERE week=?", (key,)).fetchone():
            raise HTTPException(409, "A guide was already started today.")
        db.execute("INSERT INTO auto_guides (week, state, note, at) VALUES (?,'working','Starting…',?)",
                   (key, now_here().isoformat(timespec="minutes")))
    threading.Thread(target=safely, args=(key,), daemon=True).start()
    return summary()
