"""Pinterest agent: three fresh picture pins a day with search words, and a weekly look at what gets clicks.

Pinterest works like a search engine. Pins show up when their title, description and board use the words
people type, and accounts that add fresh pins every day are shown more. So, each day this agent:

* makes three picture pins (1000 x 1500, the shape Pinterest favors) from each product's own photos, with a
  headline written from what people search for (\"personalized comic book for kids\", \"60th birthday gift
  idea\"), and seasonal words when a holiday is coming (Christmas, then Valentine's Day, Mother's Day ...),
* puts each pin on the best-matching board, with a counted link for its search theme,
* sends them through Buffer at three different times of day.

Every Monday it reads which search themes sent people to the store, pins more of those, sets aside themes
nobody clicks, and asks the owner yes or no before stopping pins for a whole product. It never spends money,
never deletes anything, and posts only these three pins a day.
"""
from contextlib import closing
import datetime
import hashlib
import json
import logging
import os
import re
import secrets
import textwrap
from io import BytesIO
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from backend import product_results

router = APIRouter()
log = logging.getLogger(__name__)
ZONE = ZoneInfo("America/Los_Angeles")
SLOTS = ((8, 20), (12, 50), (19, 35))   # three pins a day, Pacific time
LATE = 3                               # hours after a slot when a missed pin is skipped instead of sent late
RUN_DAY, RUN_HOUR = 0, 10              # weekly look: Monday 10 in the morning, after the advertising agent
WINDOW, QUIET_DAYS = 28, 14
MIN_CLICKS, WINNERS = 2, 2
DROP_PINS, STOP_PINS, KEEP = 4, 12, 2
GREEN, CREAM, GOLD = (20, 51, 43), (250, 246, 238), (233, 179, 64)

# Search themes for each product: (theme id, headline, words for the description, season or "", board hint).
# Headlines use the phrases people type into Pinterest search.
THEMES = [
    (r"comic", [
        ("comic-kids", "Personalized Comic Book Gift for Kids", "personalized comic book, custom gift for kids, your child as the superhero", "", "kids"),
        ("comic-grandchild", "Gift for a Grandchild From Just 1 Photo", "gift for grandchild, grandparent gift idea, personalized kids gift", "", "kids"),
        ("comic-hero", "Make Your Kid the Hero of Their Own Comic", "custom superhero comic, personalized storybook, unique kids gift", "", "kids"),
        ("comic-christmas", "Last-Minute Christmas Gift for Kids: Print It at Home", "last minute christmas gift, printable gift for kids, no shipping needed", "christmas", "christmas"),
        ("comic-valentine", "Valentine's Day Gift for Kids They Will Keep", "valentines gift for kids, personalized valentine, keepsake for kids", "valentine", "valentine"),
        ("comic-birthday", "Unique Birthday Gift Idea for Kids", "birthday gift for kids, personalized birthday present, custom comic", "", "birthday"),
    ]),
    (r"day we met", [
        ("met-valentine", "Valentine's Gift for Him or Her: The Day You Met, as a Newspaper", "valentines gift for him, valentines gift for her, personalized valentine gift", "valentine", "valentine"),
        ("met-boyfriend", "Unique Valentine's Gift for Boyfriend or Husband", "valentines gift for boyfriend, gift for husband, romantic keepsake", "valentine", "valentine"),
        ("met-photo", "Your Love Story on a Vintage Front Page, With Your Photo", "custom photo gift, love story print, couples gift idea", "", "gift"),
        ("met-anniversary", "Anniversary Gift Idea: The News the Day You Met", "anniversary gift for him, anniversary gift for her, how we met gift", "", "gift"),
        ("met-girlfriend", "Thoughtful Gift for Girlfriend or Wife (Print at Home)", "gift for girlfriend, gift for wife, printable romantic gift", "", "gift"),
    ]),
    (r"day i was born|newspaper|front page", [
        ("news-born", "What Happened the Day You Were Born? See the Front Page", "what happened the day i was born, birthday newspaper, vintage front page", "", "birthday"),
        ("news-60th", "60th Birthday Gift Idea: The News From Their Birth Day", "60th birthday gift, 70th birthday gift, milestone birthday idea", "", "birthday"),
        ("news-everything", "Gift for the Person Who Has Everything", "gift for someone who has everything, unique keepsake gift, printable gift", "", "gift"),
        ("news-parents", "Birthday Gift for Mom or Dad They Won't Expect", "gift for mom, gift for dad, birthday keepsake for parents", "", "birthday"),
        ("news-christmas", "Last-Minute Printable Christmas Gift for Grandparents", "last minute christmas gift, printable keepsake, gift for grandparents", "christmas", "christmas"),
        ("news-valentine", "Valentine's Gift: The Day Your Love Was Born", "valentines gift for him, valentines gift for her, personalized keepsake", "valentine", "valentine"),
        ("news-mother", "Mother's Day Gift: The News the Day Mom Was Born", "mothers day gift idea, gift for mom, personalized keepsake", "mother", "birthday"),
    ]),
    (r"raising a reader|reader at 9", [
        ("reader-howto", "How to Get Your 9 Year Old to Read", "reluctant reader, reading tips for kids, how to get kids to read", "", "kids"),
        ("reader-tracker", "Reading Tips and a Printable Reading Tracker for Kids", "printable reading tracker, reading log for kids, 3rd grade reading", "", "kids"),
        ("reader-lazy", "Your Child Isn't Lazy. Reading Just Got Harder.", "struggling reader, homeschool reading help, parenting tips", "", "parenting"),
    ]),
    (r"stop losing it|yelling", [
        ("calm-yelling", "How to Stop Yelling at Your Kids", "stop yelling at kids, calm parenting, gentle parenting tips", "", "parenting"),
        ("calm-next", "What to Do Instead of Yelling: Try This Next Time", "positive parenting, toddler tantrums, parenting printable", "", "parenting"),
    ]),
    (r"digital age|parenting in a", [
        ("digital-safety", "Parenting Teens: Online Safety Tips That Work", "online safety for teens, parenting teenagers, screen time rules", "", "parenting"),
        ("digital-groupchat", "When the Group Chat Turns on Your Kid", "cyberbullying help, group chat bullying, parenting teens", "", "parenting"),
    ]),
    (r"maya|missing moon", [
        ("maya-bedtime", "Bedtime Story Book for Toddlers: Maya and the Missing Moon", "bedtime story book, picture book ages 3 to 7, kids book gift", "", "kids"),
        ("maya-christmas", "Picture Book Gift for Kids Ages 3 to 7", "christmas book for kids, stocking stuffer book, toddler gift", "christmas", "christmas"),
    ]),
    (r"slipper", [
        ("slipper-dad", "Warm House Slippers: A Gift for Dad That Gets Used", "gift for dad, mens slippers, cozy gift for him", "", "gadget"),
        ("slipper-christmas", "Christmas Gift for Him: Warm Men's Slippers", "christmas gift for men, stocking stuffer for him, winter gift", "christmas", "christmas"),
    ]),
    (r"wire connector", [
        ("wire-connectors", "No-Strip Wire Connectors: Easy DIY Electrical Fix", "diy home repair, wire connectors, handy home gadgets", "", "gadget"),
        ("wire-gift", "Handy Gift for the DIY Dad", "gift for handyman, gift for dad, garage gadgets", "", "gadget"),
    ]),
    (r"gift guide", [
        ("guide-budget", "10 Practical Christmas Gifts That Won't Break the Budget", "christmas gift ideas, budget christmas gifts, useful gifts", "christmas", "christmas"),
        ("guide-cook", "Christmas Gift Ideas for the Home Cook", "gifts for cooks, kitchen gift ideas, christmas gifts for mom", "christmas", "christmas"),
        ("guide-house", "Useful Christmas Gifts for Around the House", "practical christmas gifts, home gadgets, gifts for dad", "christmas", "christmas"),
    ]),
    (r"response kit", [
        ("kit-school", "How to Talk to Your Child's School: Printable Parent Kit", "parent teacher communication, school printables, parenting printable", "", "parenting"),
        ("kit-bully", "What to Do When Your Child Is Bullied Online: Printable Sheets", "cyberbullying help for parents, school meeting checklist, printable", "", "parenting"),
    ]),
    (r"reading log", [
        ("log-kids", "Printable Reading Log for Kids", "reading log printable, reading tracker for kids, summer reading", "", "kids"),
        ("log-habit", "Make Reading a Daily Habit: Kids Reading Log Pack", "reading habit for kids, homeschool printable, book log", "", "kids"),
    ]),
    (r"4-week reading plan", [
        ("etsyreader-plan", "4-Week Reading Plan for 9 Year Olds (Printable)", "reading plan for kids, 3rd grade reading, reluctant reader help", "", "kids"),
    ]),
    (r"fasting blueprint", [
        ("fasting-beginners", "Intermittent Fasting for Beginners: A Balanced Guide", "intermittent fasting for beginners, fasting book, healthy habits", "", "fasting"),
        ("fasting-honest", "Intermittent Fasting Without the Quick-Fix Promises", "intermittent fasting guide, realistic weight management, fasting tips", "", "fasting"),
    ]),
    (r"partnering with schools", [
        ("partner-parents", "Parent-Teacher Communication Tips for the Digital Age", "working with your child's school, parent tips, digital parenting", "", "parenting"),
        ("partner-online", "How to Get Your Child's School to Help With Online Problems", "cyberbullying and school, parenting teens online, school help", "", "parenting"),
    ]),
    (r"cute animals", [   # before "coloring", which is the adult Christmas book
        ("animals-kids", "Animal Coloring Book for Kids Ages 3 and Up", "coloring book for kids, animal coloring pages, preschool coloring", "", "kids"),
        ("animals-easy", "Big, Easy Coloring Pages for Preschoolers", "easy coloring pages, preschool activities, kindergarten coloring", "", "kids"),
        ("animals-quiet", "Screen-Free Quiet Time Idea for Little Kids", "screen free activities for kids, quiet time activities, rainy day activities", "", "kids"),
        ("animals-birthday", "Birthday Gift Idea for a Preschooler Who Loves Animals", "birthday gift for 3 year old, birthday gift for 4 year old, gift for animal lovers", "", "birthday"),
        ("animals-valentine", "Valentine's Gift for Kids That Isn't Candy", "non candy valentines for kids, valentines gift for preschoolers, coloring gift", "valentine", "valentine"),
    ]),
    (r"season for everyone|coloring", [
        ("season-coloring", "Christmas Coloring Book for Adults With Reflection Prompts", "christmas coloring pages, adult coloring book, gratitude journal", "christmas", "coloring"),
    ]),
]
# Until Christmas the two Christmas gifts come first (the owner's choice on Dec 11) and the gift guide, whose
# Amazon links count toward the 3-sales goal, comes next. The PDF parenting guides get a bigger share all
# year, since parenting tips are searched on Pinterest all year (the owner's choice on Dec 16).
WEIGHTS = ((r"day we met", 2), (r"comic", 3), (r"day i was born|newspaper", 3), (r"gift guide", 2), (r"raising a reader|stop losing it", 2))
WEIGHTS_AFTER_CHRISTMAS = ((r"day we met", 3), (r"comic", 2), (r"day i was born|newspaper", 2), (r"raising a reader|stop losing it", 2))

# Things sold outside TrafficLift's saved products: the gift guide post, Etsy printables and two books,
# and (Dec 18) The Day We Met newspaper on Etsy, pinned most from Dec 26 to Valentine's Day.
# (Dec 24) My First Cute Animals Coloring Book, printed and shipped by Printful through Etsy.
# Each has its own store page, a picture to put on the pin, and its own search words (Dec 16).
ETSY = "https://i.etsystatic.com/67270499/r/il/%s/il_fullxfull.%s.jpg"
EXTRAS = [
    ("x-gift-guide", {"name": "Practical Christmas Gift Guide", "destination": "https://keepitrealnow.com/practical-christmas-gifts-on-a-budget/",
                      "feature": "10 useful gifts that won't break the budget"},
     ["https://keepitrealnow.com/wp-content/uploads/2026/12/practical-christmas-gifts-2026-gift-guide.jpg",
      "https://keepitrealnow.com/wp-content/uploads/2026/12/christmas-gifts-for-the-home-cook.jpg",
      "https://keepitrealnow.com/wp-content/uploads/2026/12/christmas-gifts-for-around-the-house.jpg",
      "https://keepitrealnow.com/wp-content/uploads/2026/12/christmas-gifts-for-someone-special.jpg"]),
    ("x-etsy-kit", {"name": "Family-School Response Kit (Etsy printable)",
                    "destination": "https://www.etsy.com/listing/4637493616/family-school-response-kit-8-printable",
                    "feature": "8 printable sheets for working with your child's school"},
     [ETSY % ("7d3db2/9019982632", "9019982632_dicq")]),
    ("x-etsy-log", {"name": "Printable Reading Log Pack (Etsy)",
                    "destination": "https://www.etsy.com/listing/4635716030/printable-reading-log-pack-for-kids-6",
                    "feature": "Printable reading logs that make reading a daily habit"},
     [ETSY % ("edc161/9055040487", "9055040487_o1z0")]),
    ("x-etsy-reader", {"name": "4-Week Reading Plan for 9 Year Olds (Etsy printable)",
                       "destination": "https://www.etsy.com/listing/4635689155/raising-a-reader-at-9-4-week-reading",
                       "feature": "A 4-week reading plan for 9 year olds"},
     [ETSY % ("e037f7/9007063822", "9007063822_2n0o")]),
    ("x-fasting", {"name": "The Fasting Blueprint", "destination": "https://www.amazon.com/dp/B0HSXSDDPH?tag=keepitreal039-20",
                   "feature": "A clear, balanced guide to intermittent fasting, without quick-fix promises", "affiliate": True},
     ["https://keepitrealnow.com/wp-content/uploads/2026/11/the-fasting-blueprint-cover.jpg"]),
    ("x-partnering", {"name": "Partnering with Schools in the Digital Age",
                      "destination": "https://keepitrealnow.com/partnering-with-schools-in-the-digital-age/",
                      "feature": "How parents and schools can work together on online problems"},
     ["https://keepitrealnow.com/wp-content/uploads/2026/12/Partnering-with-Schools-Cover-Option-2-1600x2473-1.jpg",
      "https://keepitrealnow.com/wp-content/uploads/2026/12/Partnering-with-Schools-Cover-Option-2-1600x2473-1-663x1024.jpg"]),
    ("x-etsy-met", {"name": "The Day We Met Newspaper (Etsy)",
                    "destination": "https://www.etsy.com/listing/4643514594/the-day-we-met-newspaper-personalized",
                    "feature": "A vintage newspaper front page about the day you met, with your own photo"},
     [ETSY % ("0979d4/9111625043", "9111625043_l8g8"), ETSY % ("eea8ed/9111625031", "9111625031_sy1g")]),
    ("x-etsy-animals", {"name": "My First Cute Animals Coloring Book (Etsy)",
                        "destination": "https://www.etsy.com/listing/4648170191/my-first-cute-animals-coloring-book-for",
                        "feature": "A printed soft cover book with 24 big, easy animal coloring pages, shipped to you"},
     [ETSY % ("8bcb03/9098225930", "9098225930_b55l"), ETSY % ("de6470/9098226082", "9098226082_jf0g"),
      ETSY % ("440ad9/9098226120", "9098226120_d2xu")]),
]
SEASONS = {"christmas": ((11, 1), (12, 22)), "valentine": ((12, 26), (2, 12)), "mother": ((3, 25), (5, 8))}
BOARD_WORDS = {"christmas": ("christmas", "holiday"), "valentine": ("valentine",), "birthday": ("birthday", "keepsake"),
               "kids": ("kids", "educational"), "parenting": ("parenting", "teen"), "gadget": ("gadget", "home"),
               "gift": ("gift",), "coloring": ("coloring",), "fasting": ("fasting", "healthy")}
TAGS = {"comic": "#personalizedgifts #giftsforkids", "news": "#birthdaygiftideas #uniquegifts",
        "reader": "#readingtips #parentingtips", "calm": "#parentingtips #gentleparenting",
        "digital": "#parentingteens #onlinesafety", "maya": "#kidsbooks #bedtimestories",
        "slipper": "#giftsforhim #giftsfordad", "animals": "#kidscoloring #preschoolactivities", "season": "#christmascoloring #adultcoloring", "wire": "#diyhome #homeimprovement", "guide": "#christmasgiftideas #giftguide",
        "kit": "#parentingtips #printables", "log": "#readinglog #printables", "etsyreader": "#readingtips #printables",
        "fasting": "#intermittentfasting #healthyhabits", "met": "#valentinesgift #anniversarygift", "partner": "#parentingtips #digitalparenting"}


def database():
    db = product_results.database()
    db.execute("""CREATE TABLE IF NOT EXISTS pin_agent_pins (id TEXT PRIMARY KEY, day TEXT NOT NULL, slot INTEGER NOT NULL,
        product TEXT NOT NULL, theme TEXT NOT NULL, title TEXT NOT NULL, link TEXT NOT NULL, board TEXT NOT NULL,
        state TEXT NOT NULL, UNIQUE(day, slot))""")
    db.execute("""CREATE TABLE IF NOT EXISTS pin_agent_themes (theme TEXT PRIMARY KEY, status TEXT NOT NULL, since TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS pin_agent_products (product TEXT PRIMARY KEY, status TEXT NOT NULL, since TEXT NOT NULL)""")
    db.execute("CREATE TABLE IF NOT EXISTS pin_agent_weeks (week TEXT PRIMARY KEY, made TEXT NOT NULL, note TEXT NOT NULL)")
    return db


def folder():
    from backend import campaign_api
    place = campaign_api.root() / "pin-agent"
    place.mkdir(parents=True, exist_ok=True)
    return place


def now_here():
    return datetime.datetime.now(ZONE)


def is_on(db):
    return product_results.setting(db, "pin_agent_on", "1") != "0"


# ── What to pin ───────────────────────────────────────────────────────────────
def in_season(season, day):
    if not season:
        return True
    (m1, d1), (m2, d2) = SEASONS[season]
    here, start, end = (day.month, day.day), (m1, d1), (m2, d2)
    return start <= here <= end if start <= end else (here >= start or here <= end)


def guide_themes(name):
    """Search themes saved with a weekly PDF guide (backend/auto_guide.py), or []."""
    from backend import campaign_api
    with closing(campaign_api.database()) as db:
        for row in db.execute("SELECT data FROM products"):
            data = json.loads(row["data"])
            if data.get("name") == name and data.get("pins"):
                return [tuple(theme) for theme in data["pins"]]
    return []


def themes_for(name):
    own = guide_themes(name)
    if own:
        return own
    for pattern, themes in THEMES:
        if re.search(pattern, name, re.I):
            return themes
    return []


def weight(name, day=None):
    table = WEIGHTS if day is None or in_season("christmas", day) else WEIGHTS_AFTER_CHRISTMAS
    return next((w for pattern, w in table if re.search(pattern, name, re.I)), 2 if guide_themes(name) else 1)


def products():
    """[(key, product data)] for every saved product, and every extra item, that has search themes."""
    from backend import campaign_api
    found = [("holiday", campaign_api.HOLIDAY)]
    with closing(campaign_api.database()) as db:
        found += [(row["id"], json.loads(row["data"])) for row in db.execute("SELECT * FROM products ORDER BY id")]
    found += [(key, data) for key, data, _ in EXTRAS]
    return [(key, data) for key, data in found if themes_for(data["name"])]


def choose(db, day):
    """(key, product, theme) for the next pin, or None. Products share pins by weight; a product gets at most
    one pin a day while others are waiting; within a product, its least-used live theme goes next, with themes
    that earn clicks used twice as often."""
    stopped = {r[0] for r in db.execute("SELECT product FROM pin_agent_products WHERE status='stopped'")}
    marks = {r["theme"]: r["status"] for r in db.execute("SELECT * FROM pin_agent_themes")}
    since = (day - datetime.timedelta(days=WINDOW)).isoformat()
    counts = {r[0]: r[1] for r in db.execute("SELECT product, COUNT(*) FROM pin_agent_pins WHERE day>=? GROUP BY product", (since,))}
    used = {r[0]: r[1] for r in db.execute("SELECT theme, COUNT(*) FROM pin_agent_pins GROUP BY theme")}
    today = {r[0] for r in db.execute("SELECT product FROM pin_agent_pins WHERE day=?", (day.isoformat(),))}
    options = []
    for key, data in products():
        if key in stopped:
            continue
        live = [t for t in themes_for(data["name"]) if in_season(t[3], day) and marks.get(t[0]) != "dropped"]
        if not live:
            live = [t for t in themes_for(data["name"]) if in_season(t[3], day)]
        if live:
            options.append((key, data, live))
    if not options:
        return None
    fresh = [o for o in options if o[0] not in today] or options
    key, data, live = min(fresh, key=lambda o: (counts.get(o[0], 0) / weight(o[1]["name"], day), o[0]))
    # Seasonal themes go first while their season lasts; then the least used, counting favored themes at half.
    theme = min(live, key=lambda t: (not t[3], used.get(t[0], 0) / (2 if marks.get(t[0]) == "more" else 1), t[0]))
    return key, data, theme


def theme_link(data, theme):
    """The counted link for one search theme, so the weekly look can tell which words send people to the store."""
    theme = theme[0]
    store = str(data["destination"])
    affiliate = bool(data.get("affiliate"))
    with closing(product_results.database()) as db, db:
        store = product_results.own_store(db, store)
        if not product_results.countable(store, affiliate):
            return store
        channel = "pin-" + theme
        row = db.execute("SELECT code FROM tracked_links WHERE store=? AND channel=?", (store, channel)).fetchone()
        if row:
            return product_results.address(row["code"])
        code, extra = "pin-" + theme, 1
        while db.execute("SELECT 1 FROM tracked_links WHERE code=?", (code,)).fetchone():
            extra += 1
            code = "pin-%s-%d" % (theme, extra)
        db.execute("INSERT INTO tracked_links VALUES (?,?,?,?,?)",
                   (code, store, data["name"], channel, datetime.date.today().isoformat()))
        return product_results.address(code)


def description(data, theme, link):
    _, headline, words, _, _ = theme
    lines = ["%s. %s." % (headline.rstrip(".?!"), str(data.get("feature") or data["name"]).rstrip(".")),
             "Great for: %s." % words]
    if data.get("affiliate") or not product_results.countable(link, bool(data.get("affiliate"))):
        lines.append("As an Amazon Associate I earn from qualifying purchases. #ad")
    tag = theme[0].split("-")[0]
    lines.append(TAGS.get(tag, "#parentingtips #printables" if re.fullmatch(r"pdf\d+", tag) else "#giftideas"))
    return " ".join(lines)[:500]


def board_for(boards, hint):
    """The serviceId of the board whose name best fits the theme; falls back to a gift board, then the first."""
    for word in BOARD_WORDS.get(hint, ()):
        found = [b for b in boards if word in b["name"].lower()]
        if found:   # a gift board wins over, say, a Christmas coloring board
            return max(found, key=lambda b: "gift" in b["name"].lower())["serviceId"]
    for board in boards:
        if "gift" in board["name"].lower():
            return board["serviceId"]
    return boards[0]["serviceId"] if boards else ""


# ── The picture ───────────────────────────────────────────────────────────────
def photos(key):
    from backend import campaign_api
    from backend.campaigns import ASSETS
    if key == "holiday":
        return [ASSETS / (s + ".jpg") for s in ("cover", "art", "prompt")]
    extra = next((urls for k, _, urls in EXTRAS if k == key), None)
    if extra is not None:
        return extra_photos(key, extra)
    return sorted((campaign_api.root() / key).glob("*.jpg"))


def extra_photos(key, urls):
    """The extra item's pictures, downloaded once and kept. A picture that cannot be fetched is skipped."""
    import requests
    place = folder() / "extras" / key
    place.mkdir(parents=True, exist_ok=True)
    kept = []
    for n, url in enumerate(urls):
        path = place / ("%d.jpg" % n)
        if not path.is_file():
            try:
                reply = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 (TrafficLift pin maker)"})
                if reply.status_code == 200 and reply.headers.get("content-type", "").startswith("image/"):
                    path.write_bytes(reply.content)
            except Exception:
                log.warning("Pinterest agent could not fetch a picture for %s", key)
        if path.is_file():
            kept.append(path)
    if key == "x-partnering" and len(kept) > 1:
        kept = kept[:1]     # the second address is the same cover, smaller, kept only as a fallback
    return kept


def font(size):
    from PIL import ImageFont
    for path in (os.getenv("TRAFFICLIFT_FONT"), "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                 "C:/Windows/Fonts/arialbd.ttf"):
        if path and os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def scene_prompt(words, season):
    """What the Gemini background shows: a setting that fits the search theme, never the product."""
    mood = {"christmas": "a cozy Christmas living room with a tree, warm lights and wrapped gifts",
            "valentine": "a soft Valentine's Day table with pink and red hearts and flowers",
            "mother": "a bright Mother's Day breakfast table with spring flowers",
            "father": "a relaxed Father's Day den with warm wood and coffee"}.get(season or "", "")
    return mood or ("a warm, tidy home setting that suits: " + words)


def picture(key, headline, seed, scene="", made=None):
    """A 1000 x 1500 pin: the headline on a solid band, the product's own photo, the shop address.

    With a Gemini key, the area behind the product's own photo is a fitting AI scene; the product photo
    itself is never AI-made."""
    from PIL import Image, ImageDraw, ImageOps
    canvas = Image.new("RGB", (1000, 1500), CREAM)
    if scene:
        if made is None:
            from backend import gemini_media
            made = gemini_media.background(scene)
        if made:
            with Image.open(BytesIO(made)) as back:
                canvas.paste(back.convert("RGB").resize((1000, 1500)))
    draw = ImageDraw.Draw(canvas)
    pool = photos(key)
    if pool:
        with Image.open(pool[seed % len(pool)]) as photo:
            photo = ImageOps.exif_transpose(photo).convert("RGB")
            photo.thumbnail((860, 890), Image.Resampling.LANCZOS)
            left, top = (1000 - photo.width) // 2, 460 + (930 - photo.height) // 2
            if scene:   # a white frame keeps the real product clear against the scene
                draw.rectangle((left - 14, top - 14, left + photo.width + 14, top + photo.height + 14), fill="white")
            canvas.paste(photo, (left, top))
    else:   # no picture could be fetched: the pin still carries the shop address and the headline
        draw.multiline_text((500, 925), textwrap.fill("See it at keepitrealnow.com", 18), font=font(64),
                            fill=GREEN, anchor="mm", align="center", spacing=12)
    draw.rectangle((0, 0, 1000, 430), fill=GREEN)
    size = 84
    while size > 40:
        face = font(size)
        text = textwrap.fill(headline, max(10, int(1700 / size)))
        box = draw.multiline_textbbox((0, 0), text, font=face, spacing=12)
        if box[2] - box[0] <= 900 and box[3] - box[1] <= 340 and text.count("\n") <= 3:
            break
        size -= 4
    draw.multiline_text((500, 215), text, font=face, fill="white", anchor="mm", align="center", spacing=12)
    draw.rectangle((0, 1420, 1000, 1500), fill=GOLD)
    draw.text((500, 1460), "keepitrealnow.com", font=font(40), fill=GREEN, anchor="mm")
    out = BytesIO()
    canvas.save(out, format="JPEG", quality=90)
    return out.getvalue()


# ── Each day ──────────────────────────────────────────────────────────────────
def pinterest_channel():
    from backend import buffer_publisher
    if not buffer_publisher.key():
        return None
    _, found = buffer_publisher.channels()
    return next((c for c in found if c["service"] == "pinterest"), None)


def make_pin(db, day, slot, channel):
    from backend import buffer_publisher
    picked = choose(db, day)
    if not picked:
        return None
    key, data, theme = picked
    pin = secrets.token_hex(8)
    link = theme_link(data, theme)
    seed = int(hashlib.sha256(pin.encode()).hexdigest(), 16)
    path = folder() / (pin + ".jpg")
    path.write_bytes(picture(key, theme[1], seed, scene_prompt(theme[2], theme[3])))
    boards = ((channel.get("metadata") or {}).get("boards")) or []
    board = board_for(boards, theme[4])
    db.execute("INSERT INTO pin_agent_pins VALUES (?,?,?,?,?,?,?,?,?)",
               (pin, day.isoformat(), slot, key, theme[0], theme[1], link, board, "queued"))
    with closing(buffer_publisher.database()) as bdb, bdb:
        bdb.execute("""INSERT OR IGNORE INTO posts(source,identifier,channel,service,due,state,title,text,video_path,board,url)
                       VALUES('pinagent',?,?,'pinterest',?,'scheduled',?,?,?,?,?)""",
                    (pin, channel["id"], datetime.datetime.now().timestamp(), theme[1][:100],
                     description(data, theme, link), str(path), board, link))
    buffer_publisher.start()
    log.warning("PINAGENT queued %s %s", key, theme[0])
    return pin


def tick(now=None):
    """Called every half minute by the Autopilot worker: makes any pin whose time has come, then the weekly look."""
    now = now or now_here()
    try:
        with closing(database()) as db, db:
            if is_on(db):
                due = [n for n, (h, m) in enumerate(SLOTS)
                       if now.replace(hour=h, minute=m, second=0, microsecond=0) <= now
                       < now.replace(hour=h, minute=m, second=0, microsecond=0) + datetime.timedelta(hours=LATE)]
                made = {r[0] for r in db.execute("SELECT slot FROM pin_agent_pins WHERE day=?", (now.date().isoformat(),))}
                waiting = [n for n in due if n not in made]
                if waiting:
                    channel = pinterest_channel()
                    if channel:
                        make_pin(db, now.date(), waiting[0], channel)
    except Exception:
        log.exception("Pinterest agent could not make today's pin")
    if now.weekday() == RUN_DAY and now.hour >= RUN_HOUR:
        try:
            return weekly(now)
        except Exception:
            log.exception("Pinterest agent weekly look failed")
    return None


# ── Each week ─────────────────────────────────────────────────────────────────
def clicks_for(db, code_link, start):
    match = re.search(r"/go/([a-z0-9-]+)$", code_link or "")
    if not match:
        return None
    return db.execute("SELECT COALESCE(SUM(clicks),0) FROM link_clicks WHERE code=? AND day>=?",
                      (match.group(1), start)).fetchone()[0]


def weekly(now=None):
    from backend import scoreboard
    day = (now or now_here()).date()
    start = (day - datetime.timedelta(days=WINDOW)).isoformat()
    quiet = (day - datetime.timedelta(days=QUIET_DAYS)).isoformat()
    week = "%d-W%02d" % day.isocalendar()[:2]
    names = {key: data["name"] for key, data in products()}
    lines, questions = [], []
    with closing(database()) as db, db:
        scoreboard.tables(db)
        if db.execute("SELECT 1 FROM pin_agent_weeks WHERE week=?", (week,)).fetchone():
            return None
        stats = {}
        for row in db.execute("SELECT product, theme, COUNT(*) AS pins, MIN(day) AS first, MAX(link) AS link "
                              "FROM pin_agent_pins WHERE day>=? GROUP BY product, theme", (start,)):
            stats[row["theme"]] = dict(row, clicks=clicks_for(db, row["link"], start))
        if not stats:
            lines.append("No pins yet this month, so there was nothing to read.")
        by_product = {}
        for theme, s in stats.items():
            by_product.setdefault(s["product"], []).append((theme, s))
        db.execute("DELETE FROM pin_agent_themes WHERE status='more'")
        for product, rows in sorted(by_product.items()):
            name = names.get(product, "Removed product")
            pins = sum(s["pins"] for _, s in rows)
            if all(s["clicks"] is None for _, s in rows):
                lines.append("%s: %d pins. Amazon counts these clicks, so I kept its pins as they are." % (name, pins))
                continue
            clicks = sum(s["clicks"] or 0 for _, s in rows)
            rate = lambda s: (s["clicks"] or 0) / max(s["pins"], 1)
            winners = sorted((r for r in rows if (r[1]["clicks"] or 0) >= MIN_CLICKS), key=lambda r: rate(r[1]), reverse=True)[:WINNERS]
            dropped = {r[0] for r in db.execute("SELECT theme FROM pin_agent_themes WHERE status='dropped'")}
            live = len([t for t in themes_for(name) if t[0] not in dropped])
            losers = [r for r in rows if r[1]["pins"] >= DROP_PINS and not r[1]["clicks"] and r[1]["first"] <= quiet
                      and r[0] not in dropped and r not in winners][:max(0, live - KEEP)]
            for theme, _ in winners:
                db.execute("INSERT OR REPLACE INTO pin_agent_themes VALUES (?,?,?)", (theme, "more", day.isoformat()))
            for theme, _ in losers:
                db.execute("INSERT OR REPLACE INTO pin_agent_themes VALUES (?,?,?)", (theme, "dropped", day.isoformat()))
            titles = {t[0]: t[1] for t in themes_for(name)}
            line = "%s: %d pins, %d click%s to the store in 4 weeks." % (name, pins, clicks, "" if clicks == 1 else "s")
            if winners:
                line += " Pinning more of: %s." % "; ".join("“%s” (%d clicks)" % (titles.get(t, t), s["clicks"]) for t, s in winners)
            if losers:
                line += " Set aside: %s." % "; ".join("“%s”" % titles.get(t, t) for t, _ in losers)
            if not winners and not losers:
                line += " Not enough clicks yet to judge the search words."
            lines.append(line)
            if pins >= STOP_PINS and clicks == 0:
                questions.append(("pinagent-stop-%s-%s" % (product, week), "Stop making Pinterest pins for %s?" % name,
                                  "%d pins in 4 weeks and nobody clicked through to the store. Yes stops its pins so the "
                                  "three daily pins go to products that get clicks. No keeps it going." % pins))
        for key, title, detail in questions:
            scoreboard.propose(db, key, title, detail)
        if questions:
            lines.append("Needs your yes or no on the Scoreboard page: %d question%s." % (len(questions), "" if len(questions) == 1 else "s"))
        note = "\n".join(lines)
        db.execute("INSERT INTO pin_agent_weeks VALUES (?,?,?)", (week, day.isoformat(), note))
        db.execute("INSERT INTO decisions (made, text) VALUES (?,?)",
                   (day.isoformat(), "Pinterest agent weekly look: " + " ".join(lines)[:900]))
    return note


def on_answer(key, answer):
    if answer != "yes" or not key.startswith("pinagent-stop-"):
        return
    product = key[len("pinagent-stop-"):].rsplit("-", 2)[0]
    with closing(database()) as db, db:
        db.execute("INSERT OR REPLACE INTO pin_agent_products VALUES (?,?,?)", (product, "stopped", datetime.date.today().isoformat()))


# ── What the owner sees ───────────────────────────────────────────────────────
def summary():
    from backend import buffer_publisher
    with closing(database()) as db:
        on = is_on(db)
        week = db.execute("SELECT * FROM pin_agent_weeks ORDER BY week DESC LIMIT 1").fetchone()
        pins = [dict(r) for r in db.execute("SELECT id, day, product, theme, title FROM pin_agent_pins ORDER BY day DESC, slot DESC LIMIT 9")]
        week_count = db.execute("SELECT COUNT(*) FROM pin_agent_pins WHERE day>=?",
                                ((now_here().date() - datetime.timedelta(days=6)).isoformat(),)).fetchone()[0]
    with closing(buffer_publisher.database()) as bdb:
        states = {r["identifier"]: (r["state"], r["problem"]) for r in bdb.execute(
            "SELECT identifier, state, problem FROM posts WHERE source='pinagent'")}
    names = {}
    try:
        names = {key: data["name"] for key, data in products()}
    except Exception:
        pass
    label = {"published": "posted", "scheduled": "waiting", "sending": "sending", "failed": "did not post"}
    return {"on": on, "pins_this_week": week_count, "note": week["note"] if week else None, "made": week["made"] if week else None,
            "recent": [{"day": p["day"], "product": names.get(p["product"], p["product"]), "title": p["title"],
                        "picture": "/pin-art/%s.jpg" % p["id"],
                        "state": label.get(states.get(p["id"], ("",))[0], "waiting"),
                        "problem": states.get(p["id"], ("", ""))[1]} for p in pins]}


def report_lines():
    data = summary()
    lines = ["- %s. %d picture pins in the last 7 days (3 a day)." % ("ON" if data["on"] else "OFF", data["pins_this_week"])]
    failed = [p for p in data["recent"] if p["state"] == "did not post"]
    if failed:
        lines.append("- %d recent pin%s did not post: %s" % (len(failed), "" if len(failed) == 1 else "s", failed[0]["problem"][:120]))
    if data["note"]:
        lines += ["- Weekly look of %s:" % data["made"]] + ["  " + line for line in data["note"].splitlines()]
    else:
        lines.append("- First weekly look is next Monday morning.")
    return lines


@router.get("/pin-art/{name}.jpg")
def pin_art(name: str):
    """The pin pictures are public so Buffer and Pinterest can fetch them."""
    if not re.fullmatch(r"[0-9a-f]{16}", name):
        raise HTTPException(404)
    path = folder() / (name + ".jpg")
    if not path.is_file():
        raise HTTPException(404)
    return Response(path.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/api/v1/pinterest-agent/preview.jpg")
def preview(request: Request):
    """Owner-only sample of the next pin, made now and shown only to the owner. Nothing is saved or posted."""
    from backend.photo_video_api import video_guard
    from backend import gemini_media
    video_guard(request)
    day = now_here().date()
    with closing(database()) as db:
        picked = choose(db, day)
    if not picked:
        raise HTTPException(404, "No product is due for a pin.")
    key, data, theme = picked
    made = gemini_media.background(scene_prompt(theme[2], theme[3])) or b""
    jpeg = picture(key, theme[1], secrets.randbelow(1 << 30), "preview", made)
    return Response(jpeg, media_type="image/jpeg",
                    headers={"Cache-Control": "no-store", "X-Gemini-Background": "yes" if made else "no"})


class Switch(BaseModel):
    on: bool


@router.get("/api/v1/pinterest-agent")
def read(request: Request):
    from backend.photo_video_api import video_guard
    video_guard(request)
    return summary()


@router.post("/api/v1/pinterest-agent")
def switch(payload: Switch, request: Request):
    from backend.photo_video_api import video_guard
    video_guard(request)
    with closing(database()) as db, db:
        db.execute("INSERT OR REPLACE INTO product_settings VALUES ('pin_agent_on', ?)", ("1" if payload.on else "0",))
    return summary()
