"""Advertising agent: once a week it reads which video openings send people to the store, and acts on it.

Every Autopilot video carries its own counted link, one per opening (the first line of the video), so a
click to the store says which opening earned it. Each Monday morning the agent:

* makes more of what works: the two openings with the most clicks a video are used more often,
* stops what does not: an opening posted at least twice with no clicks in two weeks is set aside,
* tests one new idea: one opening that has never run goes out next for one product,
* asks the owner yes or no for anything bigger (pausing a product, a store page that gets clicks but
  no sales). Nothing bigger happens until he answers. The questions appear on the Scoreboard page,
* writes a short note of what it saw and what it changed, for the Scoreboard page and the daily email.

Choosing openings is the only thing it changes by itself. It never spends money, posts anything extra,
changes prices or touches Amazon links.
"""
from contextlib import closing
import datetime
import logging
from zoneinfo import ZoneInfo

from backend import product_results

log = logging.getLogger(__name__)
ZONE = ZoneInfo("America/Los_Angeles")
RUN_DAY, RUN_HOUR = 0, 9          # Monday, 9 in the morning, Pacific time
WINDOW = 28                       # days of results it looks at
WINNERS = 2
MIN_CLICKS = 2                    # an opening needs this many clicks before it counts as working
QUIET_DAYS = 14                   # an opening with no clicks after this long is set aside
PAUSE_POSTS = 10                  # this many videos with no clicks at all raises a pause question


def database():
    db = product_results.database()
    db.execute("""CREATE TABLE IF NOT EXISTS agent_launches (job TEXT PRIMARY KEY, product TEXT NOT NULL,
        opening INTEGER NOT NULL, made TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_openings (product TEXT NOT NULL, opening INTEGER NOT NULL,
        status TEXT NOT NULL, since TEXT NOT NULL, PRIMARY KEY (product, opening))""")
    db.execute("CREATE TABLE IF NOT EXISTS agent_weeks (week TEXT PRIMARY KEY, made TEXT NOT NULL, note TEXT NOT NULL)")
    return db


def today():
    return datetime.datetime.now(ZONE).date()


# ── Used while a video is being made ──────────────────────────────────────────
def record_launch(job, product, opening):
    try:
        with closing(database()) as db, db:
            db.execute("INSERT OR IGNORE INTO agent_launches VALUES (?,?,?,?)", (job, product, opening, today().isoformat()))
    except Exception:
        log.exception("Could not note the video's opening")


def times_run(product, opening):
    """How many earlier videos of this product used this opening."""
    try:
        with closing(database()) as db:
            return db.execute("SELECT COUNT(*) FROM agent_launches WHERE product=? AND opening=?",
                              (product, opening)).fetchone()[0]
    except Exception:
        return 0


def choose_opening(product, used, order, openings, rotate):
    """The opening for the next video of this product, or None to let the campaign maker pick as before.

    ``used`` lists the openings of this product's videos still on file, oldest first."""
    try:
        with closing(database()) as db:
            marks = {row["opening"]: (row["status"], row["since"]) for row in
                     db.execute("SELECT * FROM agent_openings WHERE product=?", (product,))}
            history = [row["opening"] for row in db.execute(
                "SELECT opening FROM agent_launches WHERE product=? ORDER BY made, rowid", (product,))]
            tested = {row["opening"] for row in db.execute(
                "SELECT l.opening FROM agent_launches l JOIN agent_openings o ON o.product=l.product AND o.opening=l.opening "
                "WHERE l.product=? AND o.status='test' AND l.made>=o.since", (product,))}
    except Exception:
        log.exception("Advertising agent unavailable; using the usual order")
        return None
    if not marks:
        return None
    history = history or list(used)
    dropped = {n for n, (status, _) in marks.items() if status == "dropped"}
    allowed = [n for n in order if n < openings and n not in dropped] or [n for n in order if n < openings]
    for n, (status, _) in marks.items():
        if status == "test" and n in allowed and n not in tested:
            return n
    last_seen = lambda n: max((i for i, v in enumerate(history) if v == n), default=-1)
    # An opening that works still waits until 3 other videos have gone out, so the same title
    # never posts twice in a few days (YouTube shows near-copies to almost no one).
    recent = set(history[-3:])
    favored = [n for n, (status, _) in marks.items() if status == "more" and n in allowed and n not in recent]
    # Every other video uses one of the openings that works, the one used longest ago.
    if favored and len(history) % 2 == 0:
        return min(favored, key=last_seen)
    fresh = [n for n in allowed if n not in history and n not in used]
    if fresh:
        return fresh[0]
    if rotate or favored:
        return min((n for n in allowed if n not in recent), key=last_seen, default=min(allowed, key=last_seen))
    return None


# ── The weekly look ───────────────────────────────────────────────────────────
def opening_stats(db, product, store, start):
    """{opening: {"videos": n, "clicks": n, "first": date}} for this product since ``start``."""
    stats = {}
    for row in db.execute("SELECT opening, COUNT(*) AS videos, MIN(made) AS first FROM agent_launches "
                          "WHERE product=? AND made>=? GROUP BY opening", (product, start)):
        stats[row["opening"]] = {"videos": row["videos"], "clicks": 0, "first": row["first"]}
    for row in db.execute("SELECT channel, code FROM tracked_links WHERE store=? AND channel LIKE 'video-o%'", (store,)):
        opening = int(row["channel"][7:])
        clicks = db.execute("SELECT COALESCE(SUM(clicks),0) FROM link_clicks WHERE code=? AND day>=?",
                            (row["code"], start)).fetchone()[0]
        stats.setdefault(opening, {"videos": 0, "clicks": 0, "first": None})["clicks"] = clicks
    return stats


def product_clicks(db, store, start):
    return db.execute("SELECT COALESCE(SUM(c.clicks),0) FROM link_clicks c JOIN tracked_links t ON t.code=c.code "
                      "WHERE t.store=? AND c.day>=?", (store, start)).fetchone()[0]


def product_sales(db, store, start):
    return db.execute("SELECT COUNT(*) FROM store_sales WHERE product=? AND refunded=0 AND day>=?",
                      (product_results.product_key(store), start)).fetchone()[0]


def active_products():
    """[(key, name, store page, affiliate)] for every product with Autopilot on."""
    import json
    from backend import autopilot, campaign_api
    with closing(autopilot.database()) as db:
        keys = [row["product"] for row in db.execute("SELECT product FROM plans WHERE enabled=1")]
    found = []
    with closing(campaign_api.database()) as db:
        for key in keys:
            if key == "holiday":
                data = campaign_api.HOLIDAY
            else:
                row = db.execute("SELECT data FROM products WHERE id=?", (key,)).fetchone()
                if not row:
                    continue
                data = json.loads(row["data"])
            found.append((key, data["name"], str(data["destination"]), bool(data.get("affiliate"))))
    return found


def earlier_openings(product_key):
    """Openings of this product's videos made before the agent started noting them."""
    from backend import campaign_api
    try:
        with closing(campaign_api.database()) as db:
            return {row[0] for row in db.execute("SELECT variant FROM jobs WHERE product=? AND variant>=0", (product_key,))}
    except Exception:
        return set()


def opening_name(product_key, opening):
    from backend.campaigns import HOLIDAY_HOOKS, PRODUCT_OPENINGS
    if product_key == "holiday":
        return HOLIDAY_HOOKS[opening][0] if 0 <= opening < len(HOLIDAY_HOOKS) else "Opening %d" % (opening + 1)
    try:        # a product with openings written for its buyer says those, not the general ones
        from backend import autopilot
        from backend.campaigns import own_hooks
        own = own_hooks({"name": autopilot.product_names().get(product_key, "")})
        if own and opening >= 0:
            return own[opening % len(own)]
    except Exception:
        pass
    return PRODUCT_OPENINGS[opening][0].replace("{name}", "…") if 0 <= opening < len(PRODUCT_OPENINGS) else "Opening %d" % (opening + 1)


def openings_for(product_key):
    from backend.campaigns import PRODUCT_HOOKS
    return 3 if product_key == "holiday" else len(PRODUCT_HOOKS)


def weekly(now=None, products=None):
    """Read the last four weeks, change the opening choices, ask the big questions, and write the note."""
    from backend import scoreboard
    day = (now or datetime.datetime.now(ZONE)).date()
    start = (day - datetime.timedelta(days=WINDOW)).isoformat()
    quiet_before = (day - datetime.timedelta(days=QUIET_DAYS)).isoformat()
    week = "%d-W%02d" % day.isocalendar()[:2]
    products = active_products() if products is None else products
    lines, questions = [], []
    test_given = False
    with closing(database()) as db, db:
        scoreboard.tables(db)
        if db.execute("SELECT 1 FROM agent_weeks WHERE week=?", (week,)).fetchone():
            return None
        # Last week's test is over: the results below decide whether it stays.
        db.execute("DELETE FROM agent_openings WHERE status='test'")
        ranked = []
        for key, name, store, affiliate in products:
            store = product_results.own_store(db, store)
            if not product_results.countable(store, affiliate):
                lines.append("%s: Amazon counts these clicks, so I left its videos as they are." % name)
                continue
            stats = opening_stats(db, key, store, start)
            videos = sum(s["videos"] for s in stats.values())
            clicks = product_clicks(db, store, start)
            sales = product_sales(db, store, start)
            ranked.append((videos, key, name))
            rate = lambda n: stats[n]["clicks"] / max(stats[n]["videos"], 1)
            winners = sorted((n for n in stats if stats[n]["clicks"] >= MIN_CLICKS), key=rate, reverse=True)[:WINNERS]
            losers = [n for n, s in stats.items() if s["videos"] >= 2 and s["clicks"] == 0
                      and s["first"] and s["first"] <= quiet_before and n not in winners]
            total = openings_for(key)
            already = {row[0] for row in db.execute("SELECT opening FROM agent_openings WHERE product=? AND status='dropped'", (key,))}
            losers = [n for n in losers if n not in already][:max(0, total - 3 - len(already))]   # always keep 3 to rotate
            db.execute("DELETE FROM agent_openings WHERE product=? AND status='more'", (key,))
            for n in winners:
                db.execute("INSERT OR REPLACE INTO agent_openings VALUES (?,?,?,?)", (key, n, "more", day.isoformat()))
            for n in losers:
                db.execute("INSERT OR REPLACE INTO agent_openings VALUES (?,?,?,?)", (key, n, "dropped", day.isoformat()))
            line = "%s: %d video%s, %d click%s to the store, %d sale%s in 4 weeks." % (
                name, videos, "" if videos == 1 else "s", clicks, "" if clicks == 1 else "s", sales, "" if sales == 1 else "s")
            if winners:
                line += " Using more of: %s" % "; ".join("“%s” (%d clicks)" % (opening_name(key, n), stats[n]["clicks"]) for n in winners) + "."
            if losers:
                line += " Stopped: %s" % "; ".join("“%s”" % opening_name(key, n) for n in losers) + "."
            if not winners and not losers:
                line += " Not enough clicks yet to judge the openings."
            lines.append(line)
            if videos >= PAUSE_POSTS and clicks == 0:
                questions.append(("agent-pause-%s-%s" % (key, week), "Pause the daily videos for %s?" % name,
                                  "%d videos in 4 weeks and nobody clicked through to the store. Yes pauses its Autopilot "
                                  "so the time goes to products that sell. No keeps it going." % videos))
            if clicks >= 15 and sales == 0 and "payhip.com" in store:
                questions.append(("agent-store-%s-%s" % (key, week), "%s gets clicks but no sales. Look at its price or store page?" % name,
                                  "%d people went to the store page in 4 weeks and none bought. Yes means you want me to "
                                  "suggest a lower price or a better store page next time we talk." % clicks))
        # One new idea a week: an opening that has never run, for the product posted most.
        for videos, key, name in sorted(ranked, reverse=True):
            tried = {row[0] for row in db.execute("SELECT opening FROM agent_launches WHERE product=?", (key,))}
            tried |= earlier_openings(key)
            marked = {row[0] for row in db.execute("SELECT opening FROM agent_openings WHERE product=?", (key,))}
            new = [n for n in range(openings_for(key)) if n not in tried and n not in marked]
            if new:
                db.execute("INSERT OR REPLACE INTO agent_openings VALUES (?,?,?,?)", (key, new[0], "test", day.isoformat()))
                lines.append("This week's test: %s opens with “%s”." % (name, opening_name(key, new[0])))
                test_given = True
                break
        if not test_given and ranked:
            lines.append("This week's test: none. Every opening has already run.")
        if not products:
            lines.append("No products have Autopilot on, so there was nothing to read.")
        for qkey, title, detail in questions:
            scoreboard.propose(db, qkey, title, detail)
        if questions:
            lines.append("Needs your yes or no on the Scoreboard page: %d question%s." % (len(questions), "" if len(questions) == 1 else "s"))
        note = "\n".join(lines)
        db.execute("INSERT INTO agent_weeks VALUES (?,?,?)", (week, day.isoformat(), note))
        db.execute("INSERT INTO decisions (made, text) VALUES (?,?)",
                   (day.isoformat(), "Advertising agent weekly look: " + " ".join(lines)[:900]))
    return note


def tick(now=None):
    """Called every half minute by the Autopilot worker. Runs the weekly look once, on Monday morning."""
    now = now or datetime.datetime.now(ZONE)
    if now.weekday() != RUN_DAY or now.hour < RUN_HOUR:
        return None
    try:
        return weekly(now)
    except Exception:
        log.exception("Advertising agent weekly look failed")
        return None


def on_answer(key, answer):
    """Carry out a yes the owner gave to one of the agent's questions."""
    if answer != "yes" or not key.startswith("agent-pause-"):
        return
    from backend import autopilot
    product = key[len("agent-pause-"):].rsplit("-", 2)[0]
    autopilot.pause(product, "you said yes to pausing it because nobody clicked through to the store.")


# ── What the owner sees ───────────────────────────────────────────────────────
def summary():
    with closing(database()) as db:
        week = db.execute("SELECT * FROM agent_weeks ORDER BY week DESC LIMIT 1").fetchone()
        marks = [dict(row) for row in db.execute("SELECT * FROM agent_openings ORDER BY product, status")]
    names = {}
    try:
        from backend import autopilot
        names = autopilot.product_names()
    except Exception:
        pass
    label = {"more": "using more", "dropped": "stopped", "test": "testing this week"}
    return {"note": week["note"] if week else None, "made": week["made"] if week else None,
            "openings": [{"product": names.get(m["product"], "Removed product"), "opening": opening_name(m["product"], m["opening"]),
                          "status": label.get(m["status"], m["status"])} for m in marks]}


def report_lines():
    data = summary()
    if not data["note"]:
        return ["- First weekly look is next Monday morning. It needs a week of videos with their own links."]
    return ["- Weekly look of %s:" % data["made"]] + ["  " + line for line in data["note"].splitlines()]
