"""Product results: for each thing on sale, how many people saw it, clicked through to the store and bought.

Three numbers, each made without typing anything in:

* Clicks. Every channel (X, Pinterest, the blog, the videos) gets its own short link, /go/<code>.
  The link counts the visit here and sends the visitor on to the store page. It can only ever
  send people to the store page saved for it.
* Sales. The Payhip store tells this server about each paid or refunded order through one private
  address. Only the order number, the product, the amount and the day are kept: never the buyer.
* Views. Read from the posts the Ad Analytics page already follows, matched by the product's name.
"""
from contextlib import closing
import datetime
import hmac
import json
import os
import re
import secrets
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from backend import growth_api
from backend import photo_video_api as studio

router = APIRouter()
CHANNELS = (("x", "X"), ("pinterest", "Pinterest"), ("blog", "Blog"), ("video", "Videos (YouTube and Facebook)"),
            ("other", "Anywhere else"))
# Programs that open a link to draw its preview card, or to index it, are not people clicking.
NOT_A_PERSON = re.compile(r"bot|crawl|spider|preview|facebookexternalhit|slurp|pinterest/|whatsapp|telegram|discord|"
                          r"slack|embedly|curl|wget|python-|headless|monitor|scan|fetch", re.I)


def database():
    db = growth_api.database()
    db.execute("""CREATE TABLE IF NOT EXISTS tracked_links (code TEXT PRIMARY KEY, store TEXT NOT NULL, name TEXT NOT NULL,
        channel TEXT NOT NULL, made TEXT NOT NULL)""")
    db.execute("CREATE TABLE IF NOT EXISTS link_clicks (code TEXT NOT NULL, day TEXT NOT NULL, clicks INTEGER NOT NULL, PRIMARY KEY(code, day))")
    db.execute("""CREATE TABLE IF NOT EXISTS store_sales (id TEXT PRIMARY KEY, product TEXT NOT NULL, name TEXT NOT NULL,
        cents INTEGER NOT NULL, currency TEXT NOT NULL, day TEXT NOT NULL, refunded INTEGER NOT NULL DEFAULT 0)""")
    db.execute("CREATE TABLE IF NOT EXISTS product_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return db


def site():
    return (os.getenv("RENDER_EXTERNAL_URL") or "https://trafficlift-pro.onrender.com").rstrip("/")


def address(code):
    return "%s/go/%s" % (site(), code)


def links_for(db, store, name):
    """This product's tracked link for every channel, made the first time it is asked for. Give it a connection from database()."""
    stem = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32].strip("-") or "product"
    found = {row["channel"]: row["code"] for row in db.execute("SELECT channel, code FROM tracked_links WHERE store=?", (store,))}
    for channel, _ in CHANNELS:
        if channel not in found:
            code, extra = "%s-%s" % (stem, channel), 1
            while db.execute("SELECT 1 FROM tracked_links WHERE code=?", (code,)).fetchone():
                extra += 1
                code = "%s-%d-%s" % (stem, extra, channel)
            db.execute("INSERT INTO tracked_links VALUES (?,?,?,?,?)", (code, store, name, channel, datetime.date.today().isoformat()))
            found[channel] = code
    return {channel: address(code) for channel, code in found.items()}


def setting(db, key, default=None):
    row = db.execute("SELECT value FROM product_settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def hook_token(db):
    """The private part of the address the store sends orders to. Made once and kept."""
    token = setting(db, "hook")
    if not token:
        token = secrets.token_urlsafe(24)
        db.execute("INSERT INTO product_settings VALUES ('hook', ?)", (token,))
    return token


@router.get("/go/{code}", include_in_schema=False)
def go(code: str, request: Request):
    """Count one visit and send the visitor to the store page saved for this link, and nowhere else."""
    with closing(database()) as db, db:
        row = db.execute("SELECT store FROM tracked_links WHERE code=?", (code.lower(),)).fetchone()
        if not row:
            raise HTTPException(404, "That link is not in use.")
        agent = request.headers.get("user-agent", "")
        if request.method == "GET" and agent and not NOT_A_PERSON.search(agent):
            db.execute("""INSERT INTO link_clicks VALUES (?,?,1)
                          ON CONFLICT(code, day) DO UPDATE SET clicks=clicks+1""", (code.lower(), datetime.date.today().isoformat()))
    return RedirectResponse(row["store"], status_code=302, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


def product_key(link):
    """The store's own short code for a product page, such as 'oqrfw' in https://payhip.com/b/oqrfw."""
    return link.rstrip("/").rsplit("/", 1)[-1].lower()


@router.post("/api/v1/store-orders/{token}", include_in_schema=False)
async def store_order(token: str, request: Request):
    """Payhip reports a paid or refunded order here. The buyer's details are never kept."""
    with closing(database()) as db, db:
        if not hmac.compare_digest(token.encode(), hook_token(db).encode()):
            raise HTTPException(404, "Not found.")
        try:
            order = json.loads((await request.body())[:200_000])
            kind, number, items = order["type"], str(order["id"])[:60], order["items"]
            signature, cents = str(order["signature"])[:128], int(order["price"])
            day = datetime.datetime.fromtimestamp(int(order["date"]), datetime.timezone.utc).date().isoformat()
        except (ValueError, KeyError, TypeError, OverflowError, OSError):
            raise HTTPException(422, "That is not a store order.")
        # Payhip signs every message the same way. The first one seen is remembered; a different one later is refused.
        known = setting(db, "signature")
        if known is None:
            db.execute("INSERT INTO product_settings VALUES ('signature', ?)", (signature,))
        elif not hmac.compare_digest(known.encode(), signature.encode()):
            raise HTTPException(403, "That order is not from the connected store.")
        if kind == "refunded":
            db.execute("UPDATE store_sales SET refunded=1 WHERE id LIKE ?", (number.replace("%", "") + ":%",))
        elif kind == "paid" and isinstance(items, list) and items:
            share = cents // len(items)
            for index, item in enumerate(items[:50]):
                key = str(item.get("product_key") or product_key(str(item.get("product_permalink") or "")))[:40].lower()
                db.execute("INSERT OR IGNORE INTO store_sales VALUES (?,?,?,?,?,?,0)",
                           ("%s:%d" % (number, index), key, str(item.get("product_name") or "Product")[:150], share,
                            str(order.get("currency") or "USD")[:8], day))
    return {"received": True}


def views_by_name():
    """The latest view count of every post the Ad Analytics page follows, as (label, platform, views)."""
    from backend import ad_results
    found = []
    with closing(ad_results.database()) as db:
        for subject in db.execute("SELECT * FROM subjects WHERE scope='Post'").fetchall():
            for report in db.execute("SELECT counts FROM reports WHERE subject=? ORDER BY end DESC, recorded DESC", (subject["id"],)):
                views = json.loads(report["counts"]).get("views")
                if views is not None:
                    found.append((subject["label"], subject["platform"], int(views)))
                    break
    return found


def overview(db):
    try:
        posts = views_by_name()
    except Exception:
        posts = []          # the view counts are an extra; clicks and sales still show without them
    products = {}
    for row in db.execute("SELECT * FROM tracked_links ORDER BY made, code").fetchall():
        product = products.setdefault(row["store"], {"name": row["name"], "store": row["store"], "channels": []})
        clicks = db.execute("SELECT COALESCE(SUM(clicks),0) FROM link_clicks WHERE code=?", (row["code"],)).fetchone()[0]
        week = db.execute("SELECT COALESCE(SUM(clicks),0) FROM link_clicks WHERE code=? AND day>=?",
                          (row["code"], (datetime.date.today() - datetime.timedelta(days=6)).isoformat())).fetchone()[0]
        product["channels"].append({"channel": dict(CHANNELS).get(row["channel"], row["channel"]), "link": address(row["code"]),
                                    "clicks": clicks, "week": week})
    sold = {}
    for row in db.execute("SELECT product, name, COUNT(*) AS sales, SUM(cents) AS cents, MAX(currency) AS currency "
                          "FROM store_sales WHERE refunded=0 GROUP BY product").fetchall():
        sold[row["product"]] = dict(row)
    rows = []
    for store, product in products.items():
        sale = sold.pop(product_key(store), None)
        watched = [{"where": platform, "post": label, "views": views} for label, platform, views in posts
                   if product["name"].lower() in label.lower()]
        rows.append(dict(product, clicks=sum(channel["clicks"] for channel in product["channels"]),
                         week=sum(channel["week"] for channel in product["channels"]),
                         views=sum(post["views"] for post in watched) if watched else None, posts=watched,
                         sales=sale["sales"] if sale else 0, money=round(sale["cents"] / 100, 2) if sale else 0.0,
                         currency=sale["currency"] if sale else "USD"))
    for sale in sold.values():          # sold in the store but not marketed from here yet
        rows.append({"name": sale["name"], "store": None, "channels": [], "clicks": None, "week": None, "views": None,
                     "posts": [], "sales": sale["sales"], "money": round(sale["cents"] / 100, 2), "currency": sale["currency"]})
    return {"products": rows, "orders_address": "%s/api/v1/store-orders/%s" % (site(), hook_token(db)),
            "orders_connected": setting(db, "signature") is not None}


@router.get("/api/v1/product-results")
def read(request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        return overview(db)


def report_lines():
    """A few plain lines for the daily email."""
    with closing(database()) as db, db:
        data = overview(db)
    lines = []
    for product in data["products"]:
        parts = ["%s views" % format(product["views"], ",") if product["views"] is not None else "views not known yet"]
        if product["clicks"] is not None:
            best = max(product["channels"], key=lambda channel: channel["clicks"], default=None)
            parts.append("%d clicks to the store%s" % (product["clicks"], " (most from %s)" % best["channel"]
                                                         if best and best["clicks"] else ""))
        parts.append("%d sale%s%s" % (product["sales"], "" if product["sales"] == 1 else "s",
                                      ", $%.2f" % product["money"] if product["sales"] else ""))
        lines.append("- %s: %s" % (product["name"], ", ".join(parts)))
    if not data["orders_connected"]:
        lines.append("- Sales are not connected yet. Paste the orders address from the Analytics page into Payhip.")
    return lines
