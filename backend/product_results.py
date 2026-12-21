"""Product results: for each thing on sale, how many people saw it, clicked through to the store and bought.

Three numbers, each made without typing anything in:

* Clicks. Every channel (X, Pinterest, the blog, the videos) gets its own short link, /go/<code>.
  The link counts the visit here and sends the visitor on to the store page. A visitor is counted
  once a day for each link, and programs that only check or preview a link are not counted. It can only ever
  send people to the store page saved for it.
* Sales. The Payhip store tells this server about each paid or refunded order through one private
  address. Only the order number, the product, the amount and the day are kept: never the buyer.
* Views. Read from the posts the Ad Analytics page already follows, matched by the product's name.
"""
from contextlib import closing
import datetime
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request

from backend import campaigns
from fastapi.responses import RedirectResponse

from backend import growth_api
from backend import photo_video_api as studio

router = APIRouter()
log = logging.getLogger(__name__)
CHANNELS = (("x", "X"), ("pinterest", "Pinterest"), ("blog", "Blog"), ("video", "Videos (YouTube and Facebook)"),
            ("tips", "Tip videos"), ("text", "Text messages"), ("other", "Anywhere else"))
# Programs that open a link to draw its preview card, or to index it, are not people clicking.
NOT_A_PERSON = re.compile(r"bot|crawl|spider|preview|facebookexternalhit|slurp|pinterest/|whatsapp|telegram|discord|"
                          r"slack|embedly|curl|wget|python-|headless|monitor|scan|fetch|safety|go-http-client|axios|node-fetch|"
                         r"ahrefs|semrush|bitly|lighthouse|meta-external|facebookcatalog|google-|googleother|apis-google|bingpreview|yandex|"
                         r"okhttp|java/|libwww|httpclient|http_request|dataprovider|linkcheck|validator|proxy", re.I)
# Amazon Associates links stay exactly as Amazon made them: Amazon's rules do not allow hiding them behind
# another address, and losing the Associates account would cost more than the click count is worth.
AMAZON = re.compile(r"(^|\.)(amazon\.[a-z.]+|amzn\.to|amzn\.com|link\.amazon|a\.co)$", re.I)


def database():
    db = growth_api.database()
    db.execute("""CREATE TABLE IF NOT EXISTS tracked_links (code TEXT PRIMARY KEY, store TEXT NOT NULL, name TEXT NOT NULL,
        channel TEXT NOT NULL, made TEXT NOT NULL)""")
    db.execute("CREATE TABLE IF NOT EXISTS link_clicks (code TEXT NOT NULL, day TEXT NOT NULL, clicks INTEGER NOT NULL, PRIMARY KEY(code, day))")
    db.execute("""CREATE TABLE IF NOT EXISTS store_sales (id TEXT PRIMARY KEY, product TEXT NOT NULL, name TEXT NOT NULL,
        cents INTEGER NOT NULL, currency TEXT NOT NULL, day TEXT NOT NULL, refunded INTEGER NOT NULL DEFAULT 0)""")
    db.execute("CREATE TABLE IF NOT EXISTS product_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    # Products whose links cannot be counted here (Amazon Associates links). They still get a row.
    db.execute("CREATE TABLE IF NOT EXISTS direct_products (store TEXT PRIMARY KEY, name TEXT NOT NULL)")
    # One row per visitor, link and day, so the same visitor is counted once a day. Only a keyed
    # fingerprint is kept, never the address itself, and rows from earlier days are removed.
    db.execute("CREATE TABLE IF NOT EXISTS link_visitors (code TEXT NOT NULL, day TEXT NOT NULL, who TEXT NOT NULL, PRIMARY KEY(code, day, who))")
    return db


def a_person(request):
    """True when the visit looks like a person in a browser, not a program checking or previewing the link.

    Browsers always say which languages the reader prefers; link checkers and preview makers rarely do."""
    agent = request.headers.get("user-agent", "")
    return bool(request.method == "GET" and agent and not NOT_A_PERSON.search(agent)
                and request.headers.get("accept-language", "").strip())


def first_visit_today(db, code, request, day):
    """Note this visitor for this link today. False when they were already counted today."""
    where = request.client.host if request.client else ""
    who = hmac.new(hook_token(db).encode(), ("%s|%s|%s|%s" % (day, code, where, request.headers.get("user-agent", ""))).encode(),
                   hashlib.sha256).hexdigest()[:32]
    db.execute("DELETE FROM link_visitors WHERE day<?", (day,))
    return db.execute("INSERT OR IGNORE INTO link_visitors VALUES (?,?,?)", (code, day, who)).rowcount == 1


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


def countable(store, affiliate=False):
    """True when visits to this store page may pass through a counted link."""
    parts = urlsplit(store)
    host = parts.hostname or ""
    if parts.scheme != "https" or not host:
        return False
    return not (AMAZON.search(host) and (affiliate or "tag=" in store or not host.endswith("amazon.com")))


def own_store(db, link):
    """If the link is already one of this site's counted links, the store page it leads to."""
    link = str(link or "").strip()
    match = re.match(r"^https?://[^/]+/go/([a-z0-9-]+)/?$", link, re.I)
    if match:
        row = db.execute("SELECT store FROM tracked_links WHERE code=?", (match.group(1).lower(),)).fetchone()
        if row:
            return row["store"]
    return link


def counted_link(store, name, channel, affiliate=False):
    """The link to put in a post for one channel: a counted link, or the store page itself when it cannot be counted."""
    with closing(database()) as db, db:
        store = own_store(db, store)
        if not countable(store, affiliate):
            return store
        return links_for(db, store, name).get(channel, store)


def opening_link(store, name, opening, affiliate=False):
    """The counted link for one video opening, so the agent can see which opening sends people to the store."""
    with closing(database()) as db, db:
        store = own_store(db, store)
        if not countable(store, affiliate):
            return store
        links_for(db, store, name)
        channel = "video-o%d" % opening
        row = db.execute("SELECT code FROM tracked_links WHERE store=? AND channel=?", (store, channel)).fetchone()
        if not row:
            stem = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32].strip("-") or "product"
            code, extra = "%s-v%d" % (stem, opening + 1), 1
            while db.execute("SELECT 1 FROM tracked_links WHERE code=?", (code,)).fetchone():
                extra += 1
                code = "%s-%d-v%d" % (stem, extra, opening + 1)
            db.execute("INSERT INTO tracked_links VALUES (?,?,?,?,?)", (code, store, name, channel, datetime.date.today().isoformat()))
            return address(code)
        return address(row["code"])


def counted_in(text, store):
    """The first of this site's counted links in the text that leads to this store page, or None."""
    with closing(database()) as db:
        store = own_store(db, store)
        for link in re.findall(r"https?://[^\s]+/go/[a-z0-9-]+", text or "", re.I):
            if link.startswith(site() + "/go/") and own_store(db, link) == store:
                return link
    return None


def channel_name(channel):
    if channel.startswith("pin-"):
        return "Pinterest picture pins (%s)" % channel[4:].replace("-", " ")
    if channel.startswith("video-o") and channel[7:].isdigit():
        return "Videos, opening %d" % (int(channel[7:]) + 1)
    return dict(CHANNELS).get(channel, channel)


def with_counted(product, channel):
    """A copy of a saved product whose destination is its counted link for this channel."""
    return dict(product, destination=counted_link(str(product["destination"]), product["name"], channel,
                                                  bool(product.get("affiliate"))))


def catalog():
    """Every product saved in TrafficLift, as (name, store page, affiliate)."""
    from backend import campaign_api
    found = [(campaign_api.HOLIDAY["name"], campaign_api.HOLIDAY["destination"], False)]
    with closing(campaign_api.database()) as db:
        for row in db.execute("SELECT data FROM products ORDER BY rowid"):
            data = json.loads(row["data"])
            found.append((data["name"], str(data["destination"]), bool(data.get("affiliate"))))
    return found


def safe_catalog():
    try:
        return catalog()
    except Exception:
        return []


def register_catalog(db):
    """Give every saved product its counted links, so each one has a row on the Analytics page."""
    for name, store, affiliate in catalog():
        store = own_store(db, store)
        if countable(store, affiliate):
            links_for(db, store, name)
        elif store.startswith("https://"):
            db.execute("INSERT OR IGNORE INTO direct_products VALUES (?,?)", (store, name))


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
        day = datetime.date.today().isoformat()
        if a_person(request) and first_visit_today(db, code.lower(), request, day):
            db.execute("""INSERT INTO link_clicks VALUES (?,?,1)
                          ON CONFLICT(code, day) DO UPDATE SET clicks=clicks+1""", (code.lower(), day))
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
        # Payhip signs every message with a fingerprint of the store's API key. With the key saved on the server
        # (PAYHIP_API_KEY) every message is checked against it; without it, the first one seen is remembered and a
        # different one later is refused.
        key = os.getenv("PAYHIP_API_KEY", "").strip()
        known = setting(db, "signature")
        if key and not hmac.compare_digest(hashlib.sha256(key.encode()).hexdigest().encode(), signature.lower().encode()):
            log.warning("Payhip order message refused: its signature does not match PAYHIP_API_KEY")
            raise HTTPException(403, "That order is not from the connected store.")
        if known is None:
            db.execute("INSERT INTO product_settings VALUES ('signature', ?)", (signature,))
        elif not key and not hmac.compare_digest(known.encode(), signature.encode()):
            log.warning("Payhip order message refused: a different store signature")
            raise HTTPException(403, "That order is not from the connected store.")
        db.execute("INSERT OR REPLACE INTO product_settings VALUES ('last_order_message', ?)",
                   (datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),))
        log.info("Payhip order message received: %s", kind)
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
    try:
        register_catalog(db)
    except Exception:
        log.exception("Could not read the saved products")   # the products already counted still show
    products = {}
    for row in db.execute("SELECT * FROM tracked_links ORDER BY made, code").fetchall():
        product = products.setdefault(row["store"], {"name": row["name"], "store": row["store"], "channels": []})
        clicks = db.execute("SELECT COALESCE(SUM(clicks),0) FROM link_clicks WHERE code=?", (row["code"],)).fetchone()[0]
        week = db.execute("SELECT COALESCE(SUM(clicks),0) FROM link_clicks WHERE code=? AND day>=?",
                          (row["code"], (datetime.date.today() - datetime.timedelta(days=6)).isoformat())).fetchone()[0]
        product["channels"].append({"channel": channel_name(row["channel"]), "link": address(row["code"]),
                                    "clicks": clicks, "week": week})
    sold = {}
    for row in db.execute("SELECT product, name, COUNT(*) AS sales, SUM(cents) AS cents, MAX(currency) AS currency "
                          "FROM store_sales WHERE refunded=0 GROUP BY product").fetchall():
        sold[row["product"]] = dict(row)
    rows = []
    for store, product in products.items():
        sale = sold.pop(product_key(store), None)
        watched = [{"where": platform, "post": label, "views": views} for label, platform, views in posts
                   if campaigns.about(product["name"], label)]
        rows.append(dict(product, clicks=sum(channel["clicks"] for channel in product["channels"]),
                         week=sum(channel["week"] for channel in product["channels"]),
                         views=sum(post["views"] for post in watched) if watched else None, posts=watched,
                         sales=sale["sales"] if sale else 0, money=round(sale["cents"] / 100, 2) if sale else 0.0,
                         currency=sale["currency"] if sale else "USD", clicks_note=None))
    current = {name: store for name, store, _ in safe_catalog()}
    for row in db.execute("SELECT * FROM direct_products ORDER BY name").fetchall():
        if row["store"] in products:
            continue
        if current.get(row["name"]) != row["store"]:
            continue        # an old store page this product no longer uses
        earlier = next((r for r in rows if r["name"] == row["name"]), None)
        if earlier:
            # The product moved to a store page that is linked directly (such as a tagged Amazon link).
            # Keep its earlier click counts, but every link to post from now on is the new page.
            earlier["store"] = row["store"]
            earlier["channels"] = [dict(channel, link=row["store"]) for channel in earlier["channels"]]
            earlier["clicks_note"] = "New clicks are counted in Amazon's own report"
            continue
        watched = [{"where": platform, "post": label, "views": views} for label, platform, views in posts
                   if campaigns.about(row["name"], label)]
        rows.append({"name": row["name"], "store": row["store"], "channels": [], "clicks": None, "week": None,
                     "views": sum(post["views"] for post in watched) if watched else None, "posts": watched,
                     "sales": 0, "money": 0.0, "currency": "USD",
                     "clicks_note": "Amazon counts these clicks and sales in its own report"})
    for sale in sold.values():          # sold in the store but not marketed from here yet
        rows.append({"name": sale["name"], "store": None, "channels": [], "clicks": None, "week": None, "views": None,
                     "posts": [], "sales": sale["sales"], "money": round(sale["cents"] / 100, 2), "currency": sale["currency"],
                     "clicks_note": "not marketed from here yet"})
    connected = setting(db, "signature") is not None
    state = "connected" if connected else "ready" if os.getenv("PAYHIP_API_KEY", "").strip() else "waiting"
    return {"products": rows, "orders_address": "%s/api/v1/store-orders/%s" % (site(), hook_token(db)),
            "orders_connected": connected, "orders_state": state, "last_order_message": setting(db, "last_order_message")}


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
        elif product.get("clicks_note"):
            parts.append(product["clicks_note"])
        if product["store"] is None or product["channels"] or not product.get("clicks_note"):
            parts.append("%d sale%s%s" % (product["sales"], "" if product["sales"] == 1 else "s",
                                          ", $%.2f" % product["money"] if product["sales"] else ""))
        lines.append("- %s: %s" % (product["name"], ", ".join(parts)))
    if data["orders_state"] == "waiting":
        lines.append("- Payhip has not sent a sale here yet. Sales show up after the first Payhip order.")
    return lines
