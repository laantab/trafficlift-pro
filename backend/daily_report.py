"""Plain-text daily report for the owner's morning email.

A scheduled assistant fetches this once a day and emails it to the owner. The
address carries a long private key (TRAFFICLIFT_REPORT_KEY) because that
assistant cannot sign in to Owner Studio. The report holds view counts and
posting status only: no tokens, links to private pages or customer details.

The assistant cannot always open that address when nobody is there to approve
it, so the site can also email the same text to the owner once a day. That
needs an email login in TRAFFICLIFT_REPORT_EMAIL_USER and
TRAFFICLIFT_REPORT_EMAIL_PASSWORD (for Gmail, an app password); without both,
nothing is sent.
"""
import hmac
import json
import logging
import os
import smtplib
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from backend import ad_results

log = logging.getLogger(__name__)
router = APIRouter(tags=["daily report"])


def number(value):
    return f"{int(value):,}"


def post_lines():
    """Latest counts for every tracked post, with the change since the report before it."""
    with closing(ad_results.database()) as db:
        subjects = [dict(r) for r in db.execute("SELECT * FROM subjects WHERE scope='Post' ORDER BY id")]
        found = []
        for subject in subjects:
            reports = [dict(r) for r in db.execute(
                "SELECT end,counts FROM reports WHERE subject=? ORDER BY end DESC, recorded DESC", (subject["id"],))]
            if not reports:
                found.append((-1, f"- {subject['label']} ({subject['platform']}): no numbers yet"))
                continue
            latest = json.loads(reports[0]["counts"])
            earlier = next((json.loads(r["counts"]) for r in reports[1:] if r["end"] < reports[0]["end"]), None)
            views = latest.get("views")
            parts = []
            if views is not None:
                change = ""
                if earlier and earlier.get("views") is not None:
                    change = f" ({views - earlier['views']:+,} since the last report)"
                parts.append(f"{number(views)} view{'' if views == 1 else 's'}{change}")
            for name in ("likes", "comments", "clicks"):
                if latest.get(name) is not None:
                    parts.append(f"{number(latest[name])} {name if latest[name] != 1 else name[:-1]}")
            found.append((views if views is not None else -1,
                          f"- {subject['label']} ({subject['platform']}): " + (", ".join(parts) or "no numbers yet")))
    return [line for _, line in sorted(found, key=lambda item: -item[0])]


def website_lines():
    with closing(ad_results.database()) as db:
        rows = db.execute("""SELECT r.end,r.counts FROM reports r JOIN subjects s ON s.id=r.subject
                             WHERE s.platform='Website' AND r.kind='Daily website totals'
                             ORDER BY r.end DESC LIMIT 3""").fetchall()
    lines = []
    for row in rows:
        counts = json.loads(row["counts"])
        lines.append(f"- {row['end']}: {number(counts.get('visitors', 0))} visitors, {number(counts.get('pageviews', 0))} page views")
    return lines


def account_lines():
    """Pinterest and TikTok as whole accounts: the newest saved report for each, and the change from the one before."""
    names = {"impressions": "impressions", "views": "video views", "clicks": "outbound clicks", "saves": "saves",
             "profile_views": "profile views", "likes": "likes", "comments": "comments", "shares": "shares",
             "followers": "followers"}
    lines = []
    with closing(ad_results.database()) as db:
        for platform, scope, _, reference, _ in ad_results.ACCOUNTS:
            subject = db.execute("SELECT id FROM subjects WHERE platform=? AND scope=? AND reference=?",
                                 (platform, scope, reference)).fetchone()
            reports = [dict(r) for r in db.execute(
                "SELECT start,end,counts FROM reports WHERE subject=? ORDER BY end DESC, recorded DESC LIMIT 2",
                (subject["id"],))] if subject else []
            if not reports:
                lines.append(f"- {platform}: no numbers saved yet")
                continue
            latest = json.loads(reports[0]["counts"])
            earlier = json.loads(reports[1]["counts"]) if len(reports) > 1 and reports[1]["end"] < reports[0]["end"] else {}
            parts = []
            for key, name in names.items():
                if latest.get(key) is None:
                    continue
                change = f" ({latest[key] - earlier[key]:+,})" if earlier.get(key) is not None else ""
                parts.append(f"{number(latest[key])} {name}{change}")
            period = f"{reports[0]['start']} to {reports[0]['end']}" if reports[0]["start"] else f"through {reports[0]['end']}"
            lines.append(f"- {platform} ({period}): " + (", ".join(parts) or "no numbers yet"))
    return lines


def autopilot_lines():
    from backend import autopilot
    lines = []
    for plan in autopilot.plans():
        places = [name for flag, name in (("youtube", "YouTube Shorts"), ("facebook", "Facebook Reels"),
                                          ("instagram", "Instagram Reels"), ("pinterest", "Pinterest")) if plan.get(flag)]
        lines.append(f"- {plan['name']}: {'ON' if plan['enabled'] else 'OFF'}, {' + '.join(places) or 'nowhere'} "
                     f"at {plan['time']}. {plan.get('note') or ''}".rstrip())
    return lines


PROBLEM_DAYS = 3   # a Reel that did not post is named for this many days, then leaves the report


def reel_lines(db, problems, now=None):
    """Reels counted by status. One that did not post is named with its day, and only while it is recent:
    an old failure nobody can act on would otherwise sit in every report for good."""
    now = now or time.time()
    zone = ZoneInfo(report_time()[1])
    lines = []
    for row in db.execute("SELECT state, COUNT(*) AS total FROM reels WHERE state NOT IN (%s) GROUP BY state"
                          % ",".join("?" * len(problems)), problems).fetchall():
        lines.append((row["state"], f"- {row['state']}: {row['total']}"))
    for state in problems:
        recent = db.execute("SELECT title, due FROM reels WHERE state=? AND due>=? ORDER BY due DESC",
                            (state, now - PROBLEM_DAYS * 86400)).fetchall()
        if recent:
            names = [f"  {r['title'] or 'Video'}, {datetime.fromtimestamp(r['due'], zone):%Y-%m-%d}" for r in recent]
            lines.append((state, "\n".join([f"- {state}: {len(recent)}", *names])))
    return [line for _, line in sorted(lines)]


def facebook_lines(now=None):
    from backend import facebook_publisher
    with closing(facebook_publisher.database()) as db:
        return reel_lines(db, ("failed", "check feed"), now)


def instagram_lines(now=None):
    from backend import instagram_publisher
    with closing(instagram_publisher.database()) as db:
        return reel_lines(db, ("failed", "check profile"), now)


def trial_lines():
    from backend import newspaper_trials
    rows = newspaper_trials.rows()
    return [f"- {sum(1 for r in rows if r['used'])} used of {len(rows)} made"] if rows else []


def scoreboard_lines():
    from backend import scoreboard
    return scoreboard.report_lines()


def blog_lines():
    from backend import blog_writer
    return blog_writer.report_lines()


def comment_lines():
    from backend import comment_replies
    return comment_replies.report_lines()


def agent_lines():
    from backend import ad_agent
    return ad_agent.report_lines()


def pinterest_agent_lines():
    from backend import pinterest_agent
    return pinterest_agent.report_lines()


def product_lines():
    from backend import product_results
    return product_results.report_lines()


def build(refresh=True, now=None):
    if refresh:
        try:
            ad_results.refresh_report()
        except Exception:
            pass   # Report the saved numbers when a platform cannot be reached.
    now = now or datetime.now(timezone.utc)
    sections = [("PRODUCTS (views, clicks to the store, sales)", product_lines), ("ADVERTISING AGENT (weekly look)", agent_lines),
                ("PINTEREST AGENT (3 picture pins a day)", pinterest_agent_lines),
                ("POSTS (most viewed first)", post_lines),
                ("PINTEREST AND TIKTOK (whole account)", account_lines), ("AUTOPILOT", autopilot_lines),
                ("FACEBOOK REELS BY STATUS", facebook_lines), ("INSTAGRAM REELS BY STATUS", instagram_lines),
                ("WEBSITE keepitrealnow.com", website_lines),
                ("NEWSPAPER FREE-TRIAL LINKS", trial_lines), ("SCOREBOARD", scoreboard_lines),
                ("BLOG keepitrealnow.com", blog_lines), ("COMMENTS (auto-answer)", comment_lines)]
    text = ["TrafficLift daily report", "Made " + now.strftime("%Y-%m-%d %H:%M UTC"), ""]
    for title, lines in sections:
        try:
            found = lines()
        except Exception:
            found = ["- could not be read today"]
        text += [title, *(found or ["- nothing yet"]), ""]
    return "\n".join(text)


@router.get("/api/v1/daily-report/{key}")
def daily_report(key: str):
    configured = os.getenv("TRAFFICLIFT_REPORT_KEY", "")
    if len(configured) < 32 or not hmac.compare_digest(key.encode(), configured.encode()):
        raise HTTPException(404, "Not found.")
    return PlainTextResponse(build(), headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


# ── Daily email of the same text ────────────────────────────────────────────
EMAIL_SUBJECT = "TrafficLift raw report"
RETRY_SECONDS = 15 * 60
MAX_TRIES = 4          # each try rebuilds the report; stop for the day after this many failures
tries = {}
stop = threading.Event()
worker = None
last_try = 0.0


def email_settings():
    """The email login, or None when it is not set up."""
    user = os.getenv("TRAFFICLIFT_REPORT_EMAIL_USER", "").strip()
    password = "".join(os.getenv("TRAFFICLIFT_REPORT_EMAIL_PASSWORD", "").split())   # app passwords paste with spaces
    if not user or not password:
        return None
    hour, _, minute = (os.getenv("TRAFFICLIFT_REPORT_EMAIL_TIME", "").strip() or "09:45").partition(":")
    try:
        at = int(hour) * 60 + int(minute or 0)
    except ValueError:
        at = 9 * 60 + 45
    return {"user": user, "password": password,
            "to": os.getenv("TRAFFICLIFT_REPORT_EMAIL_TO", "").strip() or user,
            "host": os.getenv("TRAFFICLIFT_REPORT_EMAIL_HOST", "").strip() or "smtp.gmail.com",
            "minute": at, "zone": os.getenv("TRAFFICLIFT_REPORT_EMAIL_ZONE", "").strip() or "America/Los_Angeles"}


def sent_day_file():
    folder = ad_results.storage() / "analytics"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "report-email-day.txt"


def send(settings, text, day):
    message = EmailMessage()
    message["Subject"] = f"{EMAIL_SUBJECT}: {day}"
    message["From"] = settings["user"]
    message["To"] = settings["to"]
    message.set_content(text)
    password = "".join(settings["password"].split())  # Google shows app passwords with spaces
    try:
        with smtplib.SMTP_SSL(settings["host"], 465, timeout=30) as server:
            server.login(settings["user"], password)
            server.send_message(message)
    except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, OSError) as first:
        # Some networks drop the direct secure port; the standard submission port with STARTTLS often still works.
        log.warning("Report email port 465 failed (%s); trying port 587", type(first).__name__)
        with smtplib.SMTP(settings["host"], 587, timeout=30) as server:
            server.starttls()
            server.login(settings["user"], password)
            server.send_message(message)


def email_tick(now=None):
    """Send today's report once, after the set time. Returns True when it was sent."""
    global last_try
    settings = email_settings()
    if not settings:
        return False
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo(settings["zone"]))
    day = local.strftime("%Y-%m-%d")
    if local.hour * 60 + local.minute < settings["minute"]:
        return False
    record = sent_day_file()
    if record.exists() and record.read_text().strip() == day:
        return False
    if time.time() - last_try < RETRY_SECONDS:
        return False
    # The count of tries is kept on disk, so a restart of the site does not start the day's tries over.
    counter = record.with_name("report-email-tries.txt")
    saved_day, _, saved = (counter.read_text().strip() if counter.exists() else "").partition(" ")
    done = int(saved) if saved_day == day and saved.isdigit() else 0
    if max(done, tries.get(day, 0)) >= MAX_TRIES:
        return False
    count = max(done, tries.get(day, 0)) + 1
    tries.clear()
    tries[day] = count
    counter.write_text("%s %d" % (day, count))
    last_try = time.time()
    send(settings, build(now=now), day)
    record.write_text(day)
    return True


# ── The same text in the server log ─────────────────────────────────────────
# The scheduled assistant that writes the owner's morning email cannot always open the report address
# or receive the site's own email. It can always read this site's log, so the day's report is written
# there once each morning, one marked line at a time. The report holds counts only, nothing private.
LOG_MARK = "DAILYREPORT"


def report_time():
    """(minutes after midnight, time zone) the morning report is due."""
    hour, _, minute = (os.getenv("TRAFFICLIFT_REPORT_EMAIL_TIME", "").strip() or "09:45").partition(":")
    try:
        at = int(hour) * 60 + int(minute or 0)
    except ValueError:
        at = 9 * 60 + 45
    return at, os.getenv("TRAFFICLIFT_REPORT_EMAIL_ZONE", "").strip() or "America/Los_Angeles"


def log_tick(now=None):
    """Write today's report to the log once, after the set time. Returns True when it was written."""
    at, zone = report_time()
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo(zone))
    day = local.strftime("%Y-%m-%d")
    if local.hour * 60 + local.minute < at:
        return False
    record = sent_day_file().with_name("report-log-day.txt")
    if record.exists() and record.read_text().strip() == day:
        return False
    record.write_text(day)      # first, so a slow or failing build is not repeated every minute
    lines = build(now=now).splitlines()
    for number_, line in enumerate(lines, start=1):
        log.info("%s %s %03d/%03d| %s", LOG_MARK, day, number_, len(lines), line)
    return True


def email_run():
    while not stop.wait(60):
        try:
            log_tick()
        except Exception as problem:
            log.warning("Daily report was not written to the log: %s", type(problem).__name__)
        try:
            email_tick()
        except Exception as problem:
            # Say why in the server log (a changed Gmail password cancels the app password, for one).
            log.warning("Daily report email was not sent: %s", type(problem).__name__)
            continue   # Try again later; the address above still works.


@router.on_event("startup")
def start_email():
    global worker
    if not worker or not worker.is_alive():
        stop.clear()
        worker = threading.Thread(target=email_run, name="daily-report-email", daemon=True)
        worker.start()


@router.on_event("shutdown")
def stop_email():
    stop.set()


@router.post("/api/v1/daily-report-email/send-now")
def send_now(request: Request):
    """Owner only: email today's report now, even after the day's automatic tries ran out. Says plainly if it fails."""
    from backend.photo_video_api import video_guard
    video_guard(request)
    settings = email_settings()
    if not settings:
        return {"sent": False, "why": "The report email is not set up."}
    now = datetime.now(timezone.utc)
    day = now.astimezone(ZoneInfo(settings["zone"])).strftime("%Y-%m-%d")
    try:
        send(settings, build(now=now), day)
    except Exception as error:
        log.warning("Report email sent by hand failed: %s", type(error).__name__)
        return {"sent": False, "why": type(error).__name__}
    sent_day_file().write_text(day)
    return {"sent": True, "to": settings["to"], "day": day}
