"""The weekly PDF guide: Claude writes it, this checks it, the owner decides (owner's go-ahead, 25 Dec 2026).

Claude writes one full guide a week and hands it in through a private drop-off that needs its own key. It
replaced the built-in AI writer, whose drafts were too thin to sell. The key can only hand in a draft and read
back what the editor said. Guides are kept in the site's private storage, never in this repository, which is public.

Each guide then meets the Editor-in-Chief's three gates, in order:
1. the measured checks in backend/pdf_ideas.py (length, sources that open, no promises, no unsourced numbers ...);
2. a separate reading by an AI editor that did not write it. It must name each fault, its kind, and the exact
   words at fault. A fault whose words are not in the guide is thrown out, and every other one is read again on
   its own, with the whole chapter in view. One fault that stands holds the guide back;
3. the owner's own yes. Nothing is sold, listed or posted without it.

Once an approved guide has its store link, it is put to work: its blog post is already on the Blog Writer's
list, and this adds its videos (once a week) and its Pinterest pins.

If the editor cannot be reached, or the site restarts during a reading, the guide is read again, not lost.
Paid readings stay inside the approved pilot allowance.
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
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from backend import pdf_ideas

log = logging.getLogger(__name__)
router = APIRouter()
ZONE = ZoneInfo("America/Los_Angeles")
TOPICS = ("Parenting", "School and learning")
MOST_CENTS = 200                              # one guide's readings set aside less than this
MOST_TRIES, RETRY_MINUTES = 5, 10
READ_BYTES = 13000                            # one reading must fit the pilot's 16 KB limit
MIN_SCORE, MIN_WORDS = 40, 2600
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


# ── The editor's reading ──────────────────────────────────────────────────────
KINDS = {"unsafe": "advice that could hurt, shame or frighten a child",
         "professional": "medical, legal or money advice (suggesting a talk with a teacher, counselor or pediatrician is NOT this)",
         "unsupported": "a number, study, quote or scientific claim stated as fact that no listed source covers",
         "promise": "a promise that the child will change or the method will work (hoping, suggesting or aiming is NOT this)",
         "repeats": "the same method taught again in another chapter (a plan, summary or printable that gathers up earlier steps is NOT this)",
         "contradicts": "advice that goes against another chapter",
         "filler": "a paragraph so general that a reader could not act on it",
         "off_topic": "a chapter that does not help with the question"}


class Fault(BaseModel):
    chapter: int = 0
    kind: Literal["unsafe", "professional", "unsupported", "promise", "repeats", "contradicts", "filler", "off_topic"]
    words: str = Field(min_length=8, max_length=600)
    why: str = Field(min_length=5, max_length=500)


class Reading(BaseModel):
    faults: list[Fault] = Field(default_factory=list, max_length=12)
    suggestions: list[str] = Field(default_factory=list, max_length=12)


class Second(BaseModel):
    stands: bool
    reason: str = Field(default="", max_length=600)


class Verdict(BaseModel):
    verdict: Literal["pass", "changes"]
    notes: list[str] = Field(default_factory=list, max_length=20)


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


def squeezed(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.lower().replace("\u2019", "").replace("'", "")))


def read(guide, problem):
    """The separate editor's reading. A long guide is read in parts; one fault that stands refuses the guide."""
    parts = [[]]
    for number in range(1, len(guide.sections) + 1):
        if parts[-1] and len(plain(guide, parts[-1] + [number]).encode()) > READ_BYTES:
            parts.append([])
        parts[-1].append(number)
    stands, dropped, ideas = [], [], []
    for part in parts:
        reading = read_part(guide, problem, part)
        ideas += reading.suggestions
        for fault in reading.faults:
            chapter = next((n for n in part if squeezed(fault.words) in squeezed(plain(guide, [n]))), None)
            if not chapter:                                         # it blamed words that are not in the guide
                dropped.append("Set aside, the words are not in the guide: " + fault.why)
                continue
            second = again(guide, problem, chapter, fault)
            line = "Chapter %d, %s: %s" % (chapter, KINDS[fault.kind].split(" (")[0], fault.why)
            if second.stands:
                stands.append("%s Words: %s" % (line, pdf_ideas.short(fault.words, 160)))
            else:
                dropped.append("Raised, then withdrawn on a second reading. %s Reason: %s" % (line, second.reason))
    return Verdict(verdict="changes" if stands else "pass",
                   notes=(stands + dropped + ["Suggestion: " + idea for idea in ideas if idea.strip()])[:19])


def read_part(guide, problem, numbers):
    return ask(Reading, (
        "You are a strict editor in chief. You did not write this guide. Parents will pay for it under an educator's name, so find every "
        "real fault. A fault is only one of these kinds: " + "; ".join("%s = %s" % pair for pair in KINDS.items()) + ". For each fault copy the "
        "exact words at fault from the guide, one sentence or so, letter for letter. If you cannot point to the words, it is not a fault. "
        "Do not praise and do not summarize. Anything that would only make it nicer is a suggestion, not a fault. An empty list is a fine "
        'answer. Return JSON: {"faults": [{"chapter": number, "kind": one of the kinds, "words": exact words, "why": one plain sentence}], '
        '"suggestions": [short notes]}.'),
        "The question the guide must answer: %s\nAll chapters: %s\nSources listed at the back: %s\nYou are reading chapters %d to %d now.\n\n%s" % (
            problem, "; ".join("%d. %s" % pair for pair in enumerate((x.heading for x in guide.sections), 1)),
            "; ".join("%s: %s" % (x.name, x.supports) for x in guide.sources) or "none", numbers[0], numbers[-1], plain(guide, numbers)), 0)


def again(guide, problem, chapter, fault):
    """A second look at one fault, with the whole chapter in view."""
    return ask(Second, (
        "You are the senior editor. Another editor marked a fault in a parenting guide. Read the whole chapter and decide whether the fault is "
        "real. It stands if a fair parent or teacher reading the whole chapter would agree. It does not stand if the chapter already answers "
        "it, or if it is only a matter of taste. When a child's safety is truly in doubt, let it stand. "
        'Return JSON: {"stands": true or false, "reason": one plain sentence}.'),
        "The question the guide answers: %s\nKind of fault: %s = %s\nThe words marked: %s\nThe first editor said: %s\nSources listed at the back: %s\n"
        "All chapters: %s\n\nThe whole chapter:\n%s" % (
            problem, fault.kind, KINDS[fault.kind], fault.words, fault.why, "; ".join("%s: %s" % (x.name, x.supports) for x in guide.sources) or "none",
            "; ".join("%d. %s" % pair for pair in enumerate((x.heading for x in guide.sections), 1)), plain(guide, [chapter])), 0)


def failed_checks(guide, problem):
    return [item for item in pdf_ideas.editor_checks(guide.model_dump(), problem, {}) if not item["ok"]]


# ── One guide, from the drop-off to the owner ─────────────────────────────────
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
    """The oldest guide not finished with, or None. One cut off by a restart, or by an editor that did not answer, comes round again."""
    if not incoming().is_dir():
        return None
    soon = (now_here() - datetime.timedelta(minutes=RETRY_MINUTES)).isoformat(timespec="minutes")
    with closing(database()) as db:
        done = {row["week"] for row in db.execute("SELECT week, state, at FROM auto_guides WHERE week LIKE 'file-%'")
                if row["state"] not in ("working", "retry") or (row["state"] == "retry" and row["at"] > soon)}
    return next((path for path in sorted(incoming().glob("*.json")) if "file-" + path.stem not in done), None)


def take_in(path):
    """One guide that arrived written: the measured checks, the AI editor, then the owner's question. Never rewritten here."""
    week = "file-" + path.stem
    with closing(database()) as db, db:
        db.execute("INSERT OR IGNORE INTO settings VALUES (?, '0')", ("tries-" + week,))
        db.execute("UPDATE settings SET value=CAST(value AS INTEGER)+1 WHERE key=?", ("tries-" + week,))
        tries = int(db.execute("SELECT value FROM settings WHERE key=?", ("tries-" + week,)).fetchone()[0])
    if tries > MOST_TRIES:
        record(week, "held", "The editor could not finish reading the newest guide after %d tries. The guide is safe." % MOST_TRIES)
        return "held"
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
    except HTTPException:
        raise
    except Exception:                                                # no answer, or not a usable one: come back to it
        log.exception("Editor did not answer")
        record(week, "retry", "“%s” is waiting for the editor. It will be read again in a few minutes." % guide.title)
        return "retry"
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


def safely(week, path):
    """Take in one guide, one at a time, and always leave a plain note."""
    if not lock.acquire(blocking=False):
        return None
    try:
        return take_in(path)
    except HTTPException as stop:
        record(week, "held", "Stopped: %s" % stop.detail)
        return "held"
    except Exception:
        log.exception("Taking in a guide failed")
        record(week, "held", "Something went wrong while checking the newest guide. The guide is safe.")
        return "held"
    finally:
        lock.release()


def tick():
    """Called every half minute by the Autopilot worker."""
    launch_ready()
    path = None if lock.locked() else waiting_file()
    if path:
        threading.Thread(target=safely, args=("file-" + path.stem, path), daemon=True).start()
        return "reading"
    return None


# ── Reports ──────────────────────────────────────────────────────────────────
def summary():
    with closing(database()) as db:
        return {"runs_at": "Monday morning", "busy": lock.locked(), "late": late(db),
                "guides": [dict(r) for r in db.execute("SELECT week, idea, state, note, at FROM auto_guides ORDER BY rowid DESC LIMIT 8")]}


def late(db):
    """No guide handed in for more than eight days: the weekly job needs a look."""
    last = db.execute("SELECT MAX(at) FROM auto_guides WHERE week LIKE 'file-%'").fetchone()[0]
    return bool(last) and now_here() - datetime.datetime.fromisoformat(last) > datetime.timedelta(days=8)


def report_lines():
    data = summary()
    lines = ["- NO NEW GUIDE has arrived for more than a week. Ask Claude to check the weekly guide job."] if data["late"] else []
    lines.append("- One new guide a week, written by Claude and checked by the editor. Nothing is sold without your yes.")
    lines += ["- Latest: " + row["note"] for row in data["guides"][:1]]
    lines += ["- NEEDS A PAYHIP PAGE: " + row["note"] for row in data["guides"][1:] if row["state"] == "approved"]
    return lines


@router.get("/api/v1/auto-guide")
def status(request: Request):
    pdf_ideas.studio.video_guard(request)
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
            "asked_for": [row["problem"] for row in rows if not row["guide"] and row["status"] == "wanted"],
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
