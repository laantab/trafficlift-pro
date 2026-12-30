"""One look at every automatic helper: what it did today, what did not work, and what waits for the owner.

This file only reads. Each helper already keeps its own record, and those records are opened read-only here,
so looking at the screen can never start, change or repeat any work. A record that is missing means the helper
has not run yet; one that cannot be read is reported as such and never guessed at.
"""
from contextlib import closing
import datetime
import json
import logging
import sqlite3
from zoneinfo import ZoneInfo

from backend import photo_video_api as studio

log = logging.getLogger(__name__)
ZONE = ZoneInfo("America/Los_Angeles")
LATE_MINUTES = 120        # a video this far past its time without starting is worth telling the owner about
SENT = ("published", "published and tracked", "public")
MADE = ("ready", "legacy")       # after a restart, a finished video whose file was already cleared is marked legacy
FAILED = ("failed", "check feed", "check profile", "check board", "needs_attention")


def rows(place, sql, args=()):
    """Read from a helper's own record without creating or changing it. A record not made yet has no rows."""
    path = studio.storage() / place
    if not path.is_file():
        return []
    with closing(sqlite3.connect("%s?mode=ro" % path.as_uri(), uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in db.execute(sql, args)]
        except sqlite3.OperationalError as problem:
            if "no such table" in str(problem):
                return []
            raise


def clock(minute):
    hour, minute = divmod(minute, 60)
    return "%d:%02d %s" % (hour % 12 or 12, minute, "PM" if hour >= 12 else "AM")


def listed(names):
    names = list(dict.fromkeys(names))
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def result(name, done=(), problems=(), waiting=(), needs=(), idle="Nothing yet today.", rest=False):
    """One helper's line. A problem outranks finished work, so it cannot be hidden by it."""
    state = "problem" if problems else "done" if done else "rest" if rest and not waiting else "waiting"
    return {"name": name, "state": state, "did": list(done) + list(waiting) or ([] if problems else [idle]),
            "problems": list(problems), "needs": list(needs)}


# ── Each helper ───────────────────────────────────────────────────────────────
def product_videos(now, start, end):
    names = {row["id"]: json.loads(row["data"]).get("name", "A product")
             for row in rows("campaigns/campaigns.sqlite", "SELECT id, data FROM products")}
    from backend import campaign_api
    names["holiday"] = campaign_api.HOLIDAY["name"]
    status = {row["id"]: row["status"] for row in rows("campaigns/campaigns.sqlite", "SELECT id, status FROM jobs")}
    newest = {row["product"]: row["job"] for row in rows(
        "campaigns/autopilot.sqlite", "SELECT job, product FROM runs WHERE made>=? AND made<? ORDER BY made", (start, end))}
    done, problems, waiting = [], [], []
    for plan in rows("campaigns/autopilot.sqlite", "SELECT * FROM plans ORDER BY minute"):
        name, note = names.get(plan["product"], "A removed product"), plan["note"] or ""
        local = now.astimezone(ZoneInfo(plan["zone"]))
        day, minute = local.date().isoformat(), local.hour * 60 + local.minute
        job = newest.get(plan["product"])
        made = status.get(job) if job else None
        if not plan["enabled"]:
            if note.startswith("Paused: ") and "you said yes to pausing" not in note:
                problems.append("%s videos are stopped: %s" % (name, note[len("Paused: "):]))
        elif made in MADE and note.startswith("Skipped today"):
            problems.append("%s: %s" % (name, note))
        elif made in MADE or (plan["last_day"] == day and note.startswith("Sent your commercial")):
            done.append("Made the %s video." % name)
        elif made == "rendering":
            waiting.append("Making the %s video now." % name)
        elif made and plan["last_day"] == day:
            problems.append("The %s video was not finished. %s" % (name, note))
        elif plan["last_day"] != day and plan["weekday"] in (-1, local.weekday()):
            if minute < plan["minute"]:
                waiting.append("%s is due at %s." % (name, clock(plan["minute"])))
            elif minute >= plan["minute"] + LATE_MINUTES:
                problems.append("The %s video was due at %s and has not been made. %s"
                                % (name, clock(plan["minute"]), note if note.startswith(("Waiting", "The site")) else ""))
            else:
                waiting.append("%s was due at %s and is waiting its turn." % (name, clock(plan["minute"])))
    return result("Product videos", done, [line.strip() for line in problems], waiting,
                  idle="No product video is due today.", rest=True)


def tip_videos(now, start, end):
    from backend import growth_plan as growth
    newest = {}
    for row in rows("growth/growth.sqlite", "SELECT day, status, made FROM videos WHERE day IS NOT NULL ORDER BY made"):
        if start <= datetime.datetime.fromisoformat(row["made"]).timestamp() < end:
            newest[row["day"]] = row["status"]
    done, problems, waiting = [], [], []
    for day, status in newest.items():
        try:
            topic = growth.entry(day)["topic"]
        except KeyError:
            topic = "A tip"
        if status == "ready":
            done.append("Made “%s”." % topic)
        elif status == "rendering":
            waiting.append("Making “%s” now." % topic)
        else:
            problems.append("“%s” %s." % (topic, "was stopped by the video editor" if status == "held" else "could not be made"))
    return result("Tip videos", done, problems, waiting, idle="No tip video made yet today.")


def posting(now, start, end):
    from backend import buffer_publisher
    found = []
    for network, place, table in (("Facebook", "campaigns/facebook.sqlite", "reels"),
                                  ("Instagram", "campaigns/instagram.sqlite", "reels"),
                                  ("Pinterest", "campaigns/pinterest.sqlite", "pins")):
        found += [(network, row["state"], row["title"], "") for row in rows(
            place, "SELECT state, title FROM %s WHERE due>=? AND due<?" % table, (start, end))]
    found += [(buffer_publisher.SERVICES.get(row["service"], row["service"]), row["state"], row["title"], row["problem"])
              for row in rows("campaigns/buffer.sqlite", "SELECT service, state, title, problem FROM posts "
                              "WHERE source!='pinagent' AND due>=? AND due<?", (start, end))]
    if (studio.storage() / "publishing" / "publishing.sqlite3").is_file():
        from backend import publishing_store
        for job in publishing_store.jobs():
            if job["state"] != "review" and start <= job["events"][-1]["at"] < end:
                found.append(("YouTube", job["state"], job["snapshot"].get("title", "A video"), job.get("message") or ""))
    sent, problems, waiting = {}, [], 0
    for network, state, title, why in found:
        if state in SENT:
            sent[network] = sent.get(network, 0) + 1
        elif state == "failed":
            problems.append("“%s” did not post to %s.%s" % (title, network, " " + why if why else ""))
        elif state in FAILED:
            problems.append("%s has not confirmed “%s”. It may be live, so look there before posting it again." % (network, title))
        elif state in ("scheduled", "sending", "uploading", "submitting", "queued", "reconciling", "uploaded", "processing"):
            waiting += 1
    done = ["Sent " + listed("%d to %s" % (count, network) for network, count in sorted(sent.items())) + "."] if sent else []
    return result("Posting", done, problems, ["%d still on the way." % waiting] if waiting else [], idle="Nothing posted yet today.")


def pinterest_pins(now, start, end):
    off = rows("growth/growth.sqlite", "SELECT value FROM product_settings WHERE key='pin_agent_on'")
    if off and off[0]["value"] == "0":
        return {**result("Pinterest agent"), "state": "off", "did": ["Turned off."]}
    states = {row["identifier"]: row for row in rows(
        "campaigns/buffer.sqlite", "SELECT identifier, state, problem FROM posts WHERE source='pinagent'")}
    sent, waiting, problems = 0, 0, []
    for pin in rows("growth/growth.sqlite", "SELECT id, title FROM pin_agent_pins WHERE day=?", (now.date().isoformat(),)):
        post = states.get(pin["id"], {"state": "scheduled", "problem": ""})
        if post["state"] == "published":
            sent += 1
        elif post["state"] == "failed":
            problems.append(("The pin “%s” did not post. %s" % (pin["title"], post["problem"])).strip())
        else:
            waiting += 1
    return result("Pinterest agent", ["Sent %d of 3 picture pins." % sent] if sent else [], problems,
                  ["%d on the way." % waiting] if waiting else [], idle="No pins yet today.")


def blog(now, start, end):
    off = rows("growth/growth.sqlite", "SELECT value FROM auto_blog_settings WHERE key='on'")
    if off and off[0]["value"] == "0":
        return {**result("Blog writer"), "state": "off", "did": ["Turned off."]}
    day = rows("growth/growth.sqlite", "SELECT state, note FROM auto_blog_days WHERE day=?", (now.date().isoformat(),))
    if not day:
        return result("Blog writer", idle="No post yet today.")
    state, note = day[0]["state"], day[0]["note"]
    if state == "published":
        return result("Blog writer", [note])
    if state == "working":
        return result("Blog writer", waiting=[note])
    return result("Blog writer", problems=[note])


def guides(now, start, end):
    done, problems, waiting, needs = [], [], [], []
    for row in rows("growth/growth.sqlite", "SELECT g.state, g.note, g.at, p.store FROM auto_guides g "
                    "LEFT JOIN pdf_ideas p ON p.id=g.idea ORDER BY g.rowid"):
        if row["state"] == "approved" and not row["store"]:
            needs.append("A guide you approved still needs its Payhip page. Ask Claude to list it.")
        if not start <= datetime.datetime.fromisoformat(row["at"]).timestamp() < end:
            continue
        {"held": problems, "working": waiting, "retry": waiting}.get(row["state"], done).append(row["note"])
    return result("Guide writer", done, problems, waiting, needs, idle="No new guide today. They are due Monday and Thursday.",
                  rest=now.weekday() not in (0, 3))


def comments(now, start, end):
    settings = {row["key"]: row["value"] for row in rows("campaigns/comment-replies.sqlite", "SELECT key, value FROM settings")}
    if settings.get("on") == "0":
        return {**result("Comment answers"), "state": "off", "did": ["Turned off."]}
    found = rows("campaigns/comment-replies.sqlite", "SELECT * FROM comments WHERE at>=? AND at<?", (start, end))
    replied = sum(1 for row in found if row["action"] == "replied")
    needs = ["%s asked on %s: “%s”" % (row["author"] or "Someone", {"youtube": "YouTube", "facebook": "Facebook"}.get(
        row["platform"], row["platform"]), (row["text"] or "")[:140]) for row in found if row["action"] == "owner"]
    last = float(settings.get("last_run", 0))
    if not last:
        return result("Comment answers", idle="Has not checked yet.")
    if now.timestamp() - last > 6 * 3600:
        return result("Comment answers", problems=["Has not checked for comments in more than 6 hours."], needs=needs)
    return result("Comment answers", ["Checked. Answered %d comment%s today." % (replied, "" if replied == 1 else "s")], needs=needs)


def drive(now, start, end):
    found = rows("campaigns/drive.sqlite", "SELECT name, state, problem FROM copies WHERE at>=? AND at<?", (start, end))
    saved = sum(1 for row in found if row["state"] == "saved")
    return result("Google Drive copies", ["Saved %d video%s to your Drive." % (saved, "" if saved == 1 else "s")] if saved else [],
                  [("“%s” could not be copied. %s" % (row["name"], row["problem"])).strip() for row in found if row["state"] == "failed"],
                  ["%d copy will be tried again." % sum(1 for row in found if row["state"] == "waiting")]
                  if any(row["state"] == "waiting" for row in found) else [], idle="No new videos to copy yet today.")


def advertising(now, start, end):
    week = rows("growth/growth.sqlite", "SELECT made FROM agent_weeks ORDER BY week DESC LIMIT 1")
    if week and week[0]["made"] == now.date().isoformat():
        return result("Advertising agent", ["Did its weekly look."])
    return result("Advertising agent", idle="Works on Mondays." + (" Last look: %s." % week[0]["made"] if week else ""),
                  rest=now.weekday() != 0)


def morning_report(now, start, end):
    from backend import daily_report
    minute, zone = daily_report.report_time()
    local = now.astimezone(ZoneInfo(zone))
    record = studio.storage() / "analytics" / "report-log-day.txt"
    if record.is_file() and record.read_text().strip() == local.date().isoformat():
        return result("Daily report", ["Wrote today's numbers."])
    if local.hour * 60 + local.minute >= minute + 60:
        return result("Daily report", problems=["Today's report was due at %s and was not written." % clock(minute)])
    return result("Daily report", idle="Due at %s." % clock(minute))


HELPERS = (("Product videos", product_videos), ("Tip videos", tip_videos), ("Posting", posting),
           ("Pinterest agent", pinterest_pins), ("Blog writer", blog), ("Guide writer", guides),
           ("Comment answers", comments), ("Google Drive copies", drive), ("Advertising agent", advertising),
           ("Daily report", morning_report))


def summary(now=None):
    now = (now or datetime.datetime.now(ZONE)).astimezone(ZONE)
    first = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = first.timestamp()
    end = datetime.datetime.combine(first.date() + datetime.timedelta(days=1), datetime.time(), ZONE).timestamp()
    found = []
    for name, look in HELPERS:
        try:
            found.append(look(now, start, end))
        except Exception:
            log.exception("Today screen could not read: %s", name)
            found.append({"name": name, "state": "unknown", "did": ["Could not be read just now."], "problems": [], "needs": []})
    return {"day": "%s, %s %d" % (now.strftime("%A"), now.strftime("%B"), now.day), "time": clock(now.hour * 60 + now.minute),
            "helpers": found}
