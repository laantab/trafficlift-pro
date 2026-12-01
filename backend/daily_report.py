"""Plain-text daily report for the owner's morning email.

A scheduled assistant fetches this once a day and emails it to the owner. The
address carries a long private key (TRAFFICLIFT_REPORT_KEY) because that
assistant cannot sign in to Owner Studio. The report holds view counts and
posting status only: no tokens, links to private pages or customer details.
"""
import hmac
import json
import os
from contextlib import closing
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse

from backend import ad_results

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


def autopilot_lines():
    from backend import autopilot
    lines = []
    for plan in autopilot.plans():
        places = [name for flag, name in (("youtube", "YouTube Shorts"), ("facebook", "Facebook Reels"),
                                          ("pinterest", "Pinterest")) if plan.get(flag)]
        label = plan["name"] + (f" (post {plan['slot']})" if plan.get("slot", 1) > 1 else "")
        label += ", Breaking News style" if plan.get("style") == "breaking" else ""
        lines.append(f"- {label}: {'ON' if plan['enabled'] else 'OFF'}, {' + '.join(places) or 'nowhere'} "
                     f"at {plan['time']}. {plan.get('note') or ''}".rstrip())
    return lines


def facebook_lines():
    from backend import facebook_publisher
    with closing(facebook_publisher.database()) as db:
        rows = db.execute("SELECT state, COUNT(*) AS total FROM reels GROUP BY state ORDER BY state").fetchall()
    return [f"- {row['state']}: {row['total']}" for row in rows]


def trial_lines():
    from backend import newspaper_trials
    rows = newspaper_trials.rows()
    return [f"- {sum(1 for r in rows if r['used'])} used of {len(rows)} made"] if rows else []


def build(refresh=True, now=None):
    if refresh:
        try:
            ad_results.refresh_report()
        except Exception:
            pass   # Report the saved numbers when a platform cannot be reached.
    now = now or datetime.now(timezone.utc)
    sections = [("POSTS (most viewed first)", post_lines), ("AUTOPILOT", autopilot_lines),
                ("FACEBOOK REELS BY STATUS", facebook_lines), ("WEBSITE keepitrealnow.com", website_lines),
                ("NEWSPAPER FREE-TRIAL LINKS", trial_lines)]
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
