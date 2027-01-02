"""Book and product campaigns using local narration and owner-supplied artwork."""
import datetime
import json
import math
import os
import subprocess
import textwrap
import zipfile
from pathlib import Path

ASSETS = Path(__file__).with_name("campaign_assets")
HOLIDAY = {
    "name": "A Season for Everyone", "format": "paperback",
    "destination": "https://www.amazon.com/dp/B0HPQFZJQD?tag=keepitreal039-20",
    "feature": "Christmas coloring scenes paired with personal reflection prompts",
    "prompt": "Something that makes me smile is…", "affiliate": True,
}
HOLIDAY_HOOKS = [
    ("Before you buy another candle, who makes you smile before they even say hello?", "Write their name here."),
    ("You never tell them why they matter. What if this Christmas you finally wrote it down?", "Something that makes me smile is…"),
    ("Before you wrap another gift card, which Christmas memory would you put on paper for them?", "Start with someone who makes you smile."),
]
# Each opening pairs the spoken hook with a title angle and a cover cue. The first
# three keep their original order so earlier campaigns still resolve.
PRODUCT_OPENINGS = [
    ("What do you actually get with {name}?", "A closer look", "What's inside?"),
    ("Curious about {name}? Take a closer look.", "One detail to see", "Look closer"),
    ("Would {name} suit you? Start with this detail.", "Is it for you?", "See for yourself"),
    ("Most people have never seen {name} like this.", "A new look", "Wait for it"),
    ("Stop scrolling. You need to see {name}.", "Worth ten seconds", "Stop scrolling"),
    ("What if the perfect gift was {name}?", "A gift idea", "Gift idea?"),
    ("Here's the part of {name} most people miss.", "The part people miss", "Most miss this"),
    ("About to scroll past {name}? Look at this first.", "Before you scroll", "Look first"),
    ("Ten seconds. That's all {name} needs to show you.", "Ten second tour", "Ten seconds"),
    ("Shopping for a gift? Look at {name} before you decide.", "Before you decide", "Before you buy"),
    ("Who do you know that would love {name}?", "Who would love this?", "Tag someone"),
    ("This is what {name} looks like up close.", "Up close", "Up close"),
]
PRODUCT_HOOKS = [hook for hook, _, _ in PRODUCT_OPENINGS]
# Openings written for the buyer of one saved product, by its name in lower case. They open on the
# buyer's own question, the way the tip videos do, instead of on the product's name. There is one
# for each numbered opening above, so every numbered opening is still a different video.
# Each is (spoken hook, cover cue).
BUYER_OPENINGS = {
    "what happened on the day i was born": [
        ("What do you give someone who has everything? Before you buy 1 more thing, see this.", "Not More Stuff"),
        ("You know someone turning 70. Before you guess at a gift, see what happened that day.", "Stop Guessing"),
        ("Before you pay for shipping, stop. Why not print this gift at home tonight?", "No Waiting"),
        ("You have until Dec 25. What was the world doing the day Mom was born?", "Her Front Page"),
        ("What was happening the day your mom was born? Print it before Christmas.", "She Was Born"),
        ("Running late on a gift? Stop. You can print this 1 before the stores open.", "Running Behind?"),
        ("You only turn 60 once. What did the newspaper say the day you arrived?", "Your Headline"),
        ("You can stop hunting for a gift. Print the day they were born before Christmas.", "Print Their Day"),
        ("Tired of gift cards? Before you buy 1 more, see their birthday front page.", "Their Newspaper"),
        ("Your grandkids never saw the world you were born into. What would the front page show them?", "Your World"),
        ("You have 1 name left on your list. Why not print the day they were born?", "Last Gift"),
        ("Which headline ran the day you were born? Most people never find out, but you can.", "Find Out"),
    ],
    "comic book creator": [
        ("Your grandchild has every toy. Before you buy 1 more, what if they starred in a comic?", "Starring Them"),
        ("Stop buying your kid another toy before you see what 1 photo can become.", "Skip The Toy"),
        ("Never sure what to get a grandchild? Before you guess, you only need 1 photo.", "For Grandkids"),
        ("Before you check out with 1 more toy, ask which superhero your kid would be.", "Which Hero?"),
        ("You have a comic fan at home. Before their birthday, see what 1 photo can do.", "They Star"),
        ("Why waste money on 1 more toy when you could make your kid the superhero?", "Your Kid Stars"),
        ("You will never find this gift in a store. Why? It starts with 1 photo of your child.", "Not In Stores"),
        ("Before you wrap 1 more toy, see your kid as the hero of a comic book.", "Comic Book Hero"),
        ("Too late to ship? Stop worrying. You can print this superhero comic before Dec 25.", "Prints At Home"),
        ("You need 1 photo. What superhero would your child turn into?", "Find Out"),
        ("You upload 1 photo. Your child becomes the superhero. Why buy another toy?", "Not A Toy"),
        ("Before you waste another birthday on a toy, why not make them the comic hero?", "They're The Hero"),
    ],
}
# The YouTube title that goes with each opening above. A title is short enough to read on a phone,
# carries a number or a date, and says something the cover cue does not. It does not carry the
# product's name, so titled_product() below is how a post is matched back to its product.
BUYER_TITLES = {
    "What do you give someone who has everything? Before you buy 1 more thing, see this.": "Has it all? Give them 1 day instead",
    "You know someone turning 70. Before you guess at a gift, see what happened that day.": "Turning 70? Print the day they were born",
    "Before you pay for shipping, stop. Why not print this gift at home tonight?": "0 shipping: the gift you print tonight",
    "You have until Dec 25. What was the world doing the day Mom was born?": "Dec 25 gift for Mom you print at home",
    "What was happening the day your mom was born? Print it before Christmas.": "Mom's birthday front page, ready by Dec 25",
    "Running late on a gift? Stop. You can print this 1 before the stores open.": "Late gift? Print this 1 at home tonight",
    "You only turn 60 once. What did the newspaper say the day you arrived?": "Turning 60? See your birthday front page",
    "You can stop hunting for a gift. Print the day they were born before Christmas.": "Stop gift hunting before Dec 25",
    "Tired of gift cards? Before you buy 1 more, see their birthday front page.": "Before you buy 1 more gift card, watch this",
    "Your grandkids never saw the world you were born into. What would the front page show them?": "Show the grandkids the day you were born: 1 gift",
    "You have 1 name left on your list. Why not print the day they were born?": "1 name left on your Christmas list?",
    "Which headline ran the day you were born? Most people never find out, but you can.": "Which headline ran on your birthday? 1 way to see",
    "Your grandchild has every toy. Before you buy 1 more, what if they starred in a comic?": "Grandchild has every toy? Try 1 comic",
    "Stop buying your kid another toy before you see what 1 photo can become.": "1 photo turns your kid into a superhero",
    "Never sure what to get a grandchild? Before you guess, you only need 1 photo.": "Gift for a grandchild from just 1 photo",
    "Before you check out with 1 more toy, ask which superhero your kid would be.": "Don't buy 1 more toy until you see this",
    "You have a comic fan at home. Before their birthday, see what 1 photo can do.": "For the comic fan: 1 photo, their own story",
    "Why waste money on 1 more toy when you could make your kid the superhero?": "Skip 1 toy. Make them the hero instead",
    "You will never find this gift in a store. Why? It starts with 1 photo of your child.": "The 1 gift you can't find in a store",
    "Before you wrap 1 more toy, see your kid as the hero of a comic book.": "Before you wrap 1 more toy, watch this",
    "Too late to ship? Stop worrying. You can print this superhero comic before Dec 25.": "Too late to ship? Print it by Dec 25",
    "You need 1 photo. What superhero would your child turn into?": "Which superhero is your child? 1 photo",
    "You upload 1 photo. Your child becomes the superhero. Why buy another toy?": "Upload 1 photo, get a superhero comic",
    "Before you waste another birthday on a toy, why not make them the comic hero?": "Birthday gift: 1 comic starring your kid",
}
# Openings that name Christmas. They take their turn from November 1 to December 25 and sit out the rest of the year.
CHRISTMAS_OPENINGS = {
    "You have until Dec 25. What was the world doing the day Mom was born?",
    "What was happening the day your mom was born? Print it before Christmas.",
    "You can stop hunting for a gift. Print the day they were born before Christmas.",
    "You have 1 name left on your list. Why not print the day they were born?",
    "Too late to ship? Stop worrying. You can print this superhero comic before Dec 25.",
}


# Next-up openings and closings (set Dec 18 2026 from the "ghost influencer" TikTok lesson: copy a hook
# that already works, and end every video with a reason to follow). Each product that matches runs its
# lines here first, once each, before its usual openings take their turns again.
# Each is (words found in the product's name, spoken hook, cover cue, follow line added to the closing).
NEXT_UP = [
    (("day i was born",), "Did you see what happened the day you were born?", "Your Front Page",
     "Follow for more last-minute gifts."),
    (("day i was born",), "This is the gift Grandma will cry over, and you print it at home tonight.", "Print Tonight",
     "Follow so you never run out of gift ideas."),
    (("comic book creator",), "Your kid can be the hero of their own comic book.", "Your Kid Stars",
     "Follow for more gifts kids actually remember."),
    (("comic book creator",), "Still need a gift that doesn't need shipping?", "No Shipping",
     "Follow for gifts you can still get before Christmas."),
    (("sealer",), "Did you see the price on this vacuum sealer?", "See The Price",
     "Follow for one money-saving gadget every day."),
    (("freezer", "broth"), "Stop throwing away leftover broth.", "Save Your Broth",
     "Follow for kitchen hacks that save you money."),
    (("stop losing it",), "If you yell at your kids and feel bad after, watch this.", "Stop Yelling",
     "Follow for one calm-parenting tip a day."),
    (("reader", "to read", "reading"), "Your 9-year-old hates reading? Try this tonight.", "Try Tonight",
     "Follow for more tips to get kids reading."),
    (("parenting in a digital age",), "Do you know who your teen is texting right now?", "Who Is It?",
     "Follow so you stay one step ahead of their phone."),
    (("misenware",), "Did you know these steel containers can go in the microwave?", "Metal? Microwave?",
     "Follow for kitchen upgrades worth the money."),
    (("fasting",), "The one mistake most people make on their first fast.", "First Fast",
     "Follow for simple healthy habits that stick."),
    # Set Dec 24 2026 from Trending Now: the openings of this month's breakout birthday-gift, kids'-gift
    # and AI-jobs videos (surprise reveals, "the gift every kid wants", "who wins when AI takes your job?").
    (("day i was born",), "Watch their face when they open the front page from the day they were born.", "The Reveal",
     "Follow for birthday gifts people remember."),
    (("day i was born",), "Skip the chocolate box. Give them the day they were born.", "Skip The Chocolate",
     "Follow for birthday gifts people remember."),
    (("day i was born",), "You can make this birthday gift at your kitchen table tonight.", "Make It Tonight",
     "Follow for gifts you can make at home."),
    (("day i was born",), "Turning 50 this year? See what the world was doing the day you arrived.", "Your Year",
     "Follow for birthday gifts people remember."),
    (("comic book creator",), "This is the gift every kid actually wants: a comic where they're the hero.", "They're The Hero",
     "Follow for gifts kids actually remember."),
    (("comic book creator",), "Watch your kid's face when they see themselves on the cover.", "On The Cover",
     "Follow for gifts kids actually remember."),
    (("comic book creator",), "Your kid's name is on the cover, and they're the superhero inside.", "Their Name",
     "Follow for gifts kids actually remember."),
    (("comic book creator",), "Birthday coming up? Make your kid the star of their own comic.", "Birthday Star",
     "Follow for birthday ideas kids love."),
    (("economic shift",), "Who actually wins when AI takes your job?", "Who Wins?",
     "Follow to stay ahead of what AI is doing to work."),
    (("economic shift",), "Will AI create more jobs than it takes? Most people get this wrong.", "More Jobs?",
     "Follow to stay ahead of what AI is doing to work."),
    (("economic shift",), "If AI took your job tomorrow, what would you do first?", "Tomorrow?",
     "Follow to stay ahead of what AI is doing to work."),
    (("economic shift",), "Your job is already changing because of AI. Do you know how?", "Already Changing",
     "Follow to stay ahead of what AI is doing to work."),
]



# The Day We Met, the newspaper's couples edition, from January 2 to Valentine's Day 2027. Each runs once,
# and the name, words, pictures and link all change with the opening, so the whole video is about the couple.
VALENTINE = (datetime.date(2027, 1, 2), datetime.date(2027, 2, 14))
DAY_WE_MET = [
    ("Do you remember what was in the news the day you met?", "The Day You Met"),
    ("Flowers are gone in a week. What if you gave them the day you met?", "Not Flowers"),
    ("Before you buy another box of chocolates, look at this Valentine's gift.", "Skip The Chocolate"),
    ("What was the world doing the day you two met?", "You Two"),
    ("You still need a Valentine's gift. Why not print the day you met?", "Print It"),
    ("Your love story deserves a front page.", "Front Page Love"),
    ("Could you name one headline from the day you met?", "One Headline"),
    # Added Dec 26 2026, so there is one for every day to February 14. They run in this order; the
    # last six are for people who left it late.
    ("You buy roses every year. Can they name one from last year?", "Skip The Roses"),
    ("How many days since you two met? This front page counts them for you.", "Count The Days"),
    ("Can your partner name the exact date you met? Ask before you watch this.", "Ask Them"),
    ("What was the moon doing the night you met? You can find out.", "That Night's Moon"),
    ("Who was president the day you met? It's printed right on this gift.", "Who Was President?"),
    ("What did a stamp cost the day you met? Your front page knows.", "The Price Then"),
    ("You remember the day you met. Do you know what day of the week it was?", "Which Day?"),
    ("Don't buy another teddy bear before you see this front page.", "No More Teddy Bears"),
    ("Your two names. One big headline. The day you met.", "Your Names In Print"),
    ("What would the headline say about the day you two met?", "Your Headline"),
    ("You have a photo of you two. Why not put it on the front page?", "Use That Photo"),
    ("Hard to shop for your husband? Start with the day you met.", "For Your Husband"),
    ("Your wife has enough candles. Give her the day you met.", "For Your Wife"),
    ("No idea what to get your boyfriend? Start with the day you met.", "For Your Boyfriend"),
    ("What do you get a girlfriend who says she wants nothing? Try this.", "She Said Nothing"),
    ("Married for years? When did you last talk about the day you met?", "Married For Years?"),
    ("Do your kids know the day you two met? Hang it on the wall.", "Show The Kids"),
    ("Your parents have a love story too. Give them the day they met.", "For Mom And Dad"),
    ("Grandma and Grandpa met on one ordinary day. Put it on a front page.", "How They Met"),
    ("You met online? That day still deserves a front page.", "Met Online?"),
    ("Is your partner bad at remembering dates? Frame this one.", "They'll Remember"),
    ("You only met for the first time once. Why is that day not on your wall?", "On The Wall"),
    ("What if your Valentine's card was a whole newspaper?", "Not A Card"),
    ("Your Valentine's card will end up in a drawer. This one goes in a frame.", "Frame It"),
    ("Store-bought cards don't have your names on the front page. This does.", "With Your Names"),
    ("Before you book a fancy dinner, look at this Valentine's gift.", "Before Dinner"),
    ("Long distance this Valentine's Day? Send them the day you met.", "Long Distance?"),
    ("You will never find this Valentine's gift in a store. It needs your date.", "Not In Stores"),
    ("Stuck on what to write in a Valentine's card? Put it on the front page.", "What To Write"),
    ("First Valentine's Day together? Don't guess. Use the day you met.", "Your First One"),
    ("When is your 10,000th day together? This front page tells you.", "Day 10,000"),
    ("Still no Valentine's gift? You only need a date and a printer.", "Still Nothing?"),
    ("Too late to ship a Valentine's gift? Print this one at home.", "Too Late To Ship?"),
    ("Did you forget Valentine's Day was coming? You can fix it tonight.", "Fix It Tonight"),
    ("Is the flower shop sold out? Print the day you met instead.", "Sold Out?"),
    ("You have no gift and no time. Make this one at your kitchen table.", "No Time?"),
    ("Running out of time? You can print this Valentine's gift tonight.", "Tonight"),
]
# The two middle lines take turns, so a run of videos does not say the same thing every day.
DAY_WE_MET_LINES = [
    ("The Day We Met edition is a vintage-style newspaper about your date.",
     "Add your own photo to the front page and print it at home."),
    ("The Day We Met puts your two names in a big newspaper headline.",
     "Add the date, the place and your own photo, then print it."),
    ("The Day We Met shows the president, the moon and the price of a stamp that day.",
     "Add a photo of the two of you and print it at home."),
    ("Type two names and the date into The Day We Met.",
     "You can see the whole front page free before you buy it."),
    ("The Day We Met has your date, your names and your story in numbers.",
     "Write your own message to them, then print it and frame it."),
]
DAY_WE_MET_FOLLOW = "Follow for gifts with a story behind them."
# What the posts say and link to for these videos. The page opens on the couples sample, with a free preview.
DAY_WE_MET_EDITION = {
    "name": "The Day We Met", "destination": "https://laantab.github.io/day-I-was-born-newspaper/?occasion=met",
    "feature": "Type two names and the date you met, and see your love story as a vintage front page",
    "prompt": "", "offer": "", "affiliate": False,
}
DAY_WE_MET_PICTURES = [ASSETS / name for name in ("met-couple-photo.jpg", "met-page-real-photo.jpg", "met-story-real-photo.jpg", "met-headline-real-photo.jpg")]


def pacific_today():
    """The owner's date. The server's own clock is on UTC, a day ahead by late afternoon."""
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(ZoneInfo("America/Los_Angeles")).date()


SITE = "keepitrealnow.com"


def draw_site(draw, fontfile, x, y, big=False):
    """The website, on screen in every scene (and large on the last), so viewers know where to go."""
    from PIL import ImageFont
    font = ImageFont.truetype(fontfile, 58 if big else 36)
    box = draw.textbbox((0, 0), SITE, font=font)
    w, h = box[2] - box[0], box[3] - box[1]
    pad = 26 if big else 18
    draw.rounded_rectangle((x - w//2 - pad, y - h//2 - pad, x + w//2 + pad, y + h//2 + pad), radius=30, fill="#e8742c")
    draw.text((x, y), SITE, font=font, fill="white", anchor="mm")

def next_up(product, used_hooks):
    """The first next-up (hook, cover, follow) for this product that no earlier video of it has spoken, or None."""
    name = str(product.get("name", "")).casefold()
    used = {str(h).strip().casefold() for h in used_hooks}
    for words, hook, cover, follow in NEXT_UP:
        if any(w in name for w in words) and hook.casefold() not in used:
            return hook, cover, follow
    return None


def day_we_met(product, used_hooks, today=None):
    """The next unused The Day We Met (hook, cover) while it is in season, or None."""
    today = today or pacific_today()
    if "day i was born" not in str(product.get("name", "")).casefold() or not VALENTINE[0] <= today <= VALENTINE[1]:
        return None
    used = {str(h).strip().casefold() for h in used_hooks}
    return next((pair for pair in DAY_WE_MET if pair[0].casefold() not in used), None)


def with_next_up(product, lines, used_hooks, today=None):
    """Swap in this product's next-up opening and add its follow line to the closing. Returns (product, lines)."""
    couple = day_we_met(product, used_hooks, today)
    if couple:
        ending = f"To get {DAY_WE_MET_EDITION['name']}, tap my name, then the link on my page."
        turn = DAY_WE_MET.index(couple)
        lines = [couple[0], *DAY_WE_MET_LINES[turn % len(DAY_WE_MET_LINES)], ending + " " + DAY_WE_MET_FOLLOW]
        return {**product, **DAY_WE_MET_EDITION, "edition": turn, "cover_text": couple[1], "next_up": True, "follow_line": DAY_WE_MET_FOLLOW}, lines
    chosen = next_up(product, used_hooks)
    if not chosen:
        return product, lines
    hook, cover, follow = chosen
    lines = [hook, *lines[1:-1], lines[-1].rstrip() + " " + follow]
    return {**product, "cover_text": cover, "next_up": True, "follow_line": follow}, lines


def in_christmas_season(today=None):
    today = today or datetime.date.today()
    return (today.month == 11) or (today.month == 12 and today.day <= 25)


def titled_product(title):
    """The lower-case name of the product a written title belongs to, or None."""
    wanted = str(title or "").strip().casefold()
    for name, written in BUYER_OPENINGS.items():
        if any(BUYER_TITLES.get(hook, "").casefold() == wanted for hook, _ in written):
            return name
    return None


def about(name, label):
    """True when a post's title belongs to this product: it names it, or it is one of its written titles."""
    name = str(name or "").strip().casefold()
    if not name:
        return False
    if name in str(label or "").casefold() or titled_product(label) == name:
        return True
    try:        # a title written fresh for one video, kept when the video was made
        from backend import campaign_api
        return str(campaign_api.titled_product(label) or "").casefold() == name
    except Exception:
        return False


def buyer_openings(product):
    return BUYER_OPENINGS.get(str(product.get("name", "")).strip().casefold(), [])


def own_hooks(product):
    """The spoken openings this product brings: the ones saved with it, or the ones written for its buyer."""
    written = [hook for hook, _ in buyer_openings(product)]
    if not in_christmas_season():
        written = [hook for hook in written if hook not in CHRISTMAS_OPENINGS] or written
    return product.get("hooks") or written


def plan(product, index, holiday=False):
    name = product["name"]
    if holiday:
        hook, answer = HOLIDAY_HOOKS[index]
        middle = "Color a Christmas scene, then turn to the facing page and make the memory yours."
        ending = "To get A Season for Everyone, tap my name, then the link on my page."
    else:
        # A product may bring its own openings, written for its buyer; they take turns.
        own = own_hooks(product)
        hook = own[index % len(own)] if own else PRODUCT_HOOKS[index].format(name=name)
        answer = product["feature"]
        middle = product.get("prompt") or "Here's a closer look."
        # Links in a Short's description cannot be tapped, so the last line says exactly where the link is.
        ending = f"To get {name}, tap my name, then the link on my page."
    lines = [hook, answer, middle, ending]
    if product["affiliate"]:
        lines[1] = "I earn a commission through my link. " + lines[1]
    return lines


def offer(product):
    """The saved extra offer line, ready to sit just above the product link."""
    line = (product.get("offer") or "").strip()
    return line + "\n" if line else ""


def shorts_package(product, lines):
    """Pair a product-led title with a short visual cue and the actual spoken hook."""
    if product.get("story"):
        disclosure = "I earn a commission through my link. " if product["affiliate"] else ""
        return {"format": "Story Reel", "title": lines[0][:100], "hook": lines[0],
                "cover_text": "What would you say?", "narration": lines,
                "description": disclosure + lines[2] + "\n" + lines[3] + "\n" + offer(product) + product["destination"]}
    name = product["name"].strip()
    holiday = product == HOLIDAY
    if holiday:
        index = next((i for i, (hook, _) in enumerate(HOLIDAY_HOOKS) if hook == lines[0]), 0)
        angle = ("Who makes you smile?", "Inside the Christmas journal", "A Christmas memory")[index]
        cover = ("That one person", "Finish this thought", "Remember when?")[index]
    else:
        index = next((i for i, hook in enumerate(PRODUCT_HOOKS)
                      if hook.format(name=product["name"]) == lines[0]), 0)
        _, angle, cover = PRODUCT_OPENINGS[index]
        cover = product.get("cover_text") or dict(buyer_openings(product)).get(lines[0]) or cover
    title = f"{name} | {angle}"
    if len(title) > 60:
        title = name
    if not holiday:
        # Lead with the spoken opening, the way the tip videos do: a title that reads as a question gets
        # watched, one that reads as a label does not. The product's name stays in the title so the
        # Analytics page can still match the post to its product.
        hook = lines[0].strip()
        led = hook if name.casefold() in hook.casefold() else f"{hook} | {name}"
        if len(led) <= 100:
            title = led
        # An opening written for this product's buyer brings its own short title.
        if titled_product(BUYER_TITLES.get(hook)) == name.casefold():
            title = BUYER_TITLES[hook]
        elif product.get("title_text"):
            title = product["title_text"]       # written with the opening, and checked with it
    disclosure = "I earn a commission through this link. " if product["affiliate"] else ""
    description = f"{disclosure}{name} — {product['feature'].rstrip('.')}.\n{lines[-1]}\n{offer(product)}{product['destination']}"
    from backend import hook_check
    checks = {"opening": hook_check.hook_score(lines[0]), "title": hook_check.title_check(title, cover)["score"]}
    return {"format": "Product Reel", "title": title, "cover_text": cover, "hook": lines[0],
            "narration": lines, "description": description, "checks": checks}


def posts(product, lines):
    name, link = product["name"], offer(product) + product["destination"]
    hook, detail = lines[0], product["feature"].rstrip(".")
    disclosure = "I earn a commission through this link. " if product["affiliate"] else ""
    short = shorts_package(product, lines)
    follow = (" " + product["follow_line"]) if product.get("follow_line") else ""
    if product.get("story"):
        copy = short["title"] + "\n\n" + short["description"]
        return {network: copy for network in ("youtube-shorts", "instagram-reels", "tiktok", "facebook-reels", "linkedin")}
    return {
        "youtube-shorts": short["title"] + "\n\n" + short["description"],
        "instagram-reels": f"{hook}\n\n{disclosure}A closer look inside {name}. {detail.capitalize()}.{follow}\n{link}",
        "tiktok": f"{disclosure}{hook} {name} • {detail}.{follow}\n{link}",
        "facebook-reels": f"{disclosure}{hook}\n\nTake a closer look at {name} in this reel. {lines[-1]}\n{link}",
        "linkedin": f"{disclosure}One detail worth a closer look in {name} is {detail}. This short demonstration shows it in context.\n{link}",
    }


def repair_muxed_narration(directory, rate, seconds):
    """Keep AAC reconstruction peaks below the clipping gate without another render.

    Source WAV headroom alone does not bound peaks after lossy AAC encoding.
    Measure decoded float samples (before PCM quantization can clip them), then
    if needed remux only audio from the original WAV at a lower gain.
    """
    import numpy as np

    def decoded_peak(path):
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1",
             "-ar", str(rate), "-f", "f32le", "pipe:1"],
            capture_output=True, check=True, timeout=90)
        samples = np.frombuffer(result.stdout, dtype="<f4")
        if not len(samples) or not np.isfinite(samples).all():
            raise ValueError("Decoded narration is missing or invalid.")
        return float(np.abs(samples).max())

    video = directory / "video.mp4"
    candidate = directory / "audio-headroom.mp4"
    peak = decoded_peak(video)
    if peak < .98:
        return
    gain = 1.0
    try:
        for _ in range(3):
            # AAC is not perfectly linear; measure each attempt and keep margin.
            gain *= min(.8, .8 / peak)
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-i", "video.mp4", "-i", "voice.wav",
                 "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-aac_pns", "0",
                 "-b:a", "192k", "-af", f"volume={gain:.8f}", "-t", str(seconds),
                 "-movflags", "+faststart", candidate.name],
                cwd=directory, check=True, timeout=90)
            peak = decoded_peak(candidate)
            if peak < .98:
                candidate.replace(video)
                return
        raise ValueError("Narration appears clipped after AAC headroom retry.")
    finally:
        candidate.unlink(missing_ok=True)


def render_campaign(directory, product, images, lines):
    import numpy as np
    import soundfile as sf
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    from backend.photo_video import check_video, check_narration_audio
    from backend import campaign_editor as editor
    short = shorts_package(product, lines)
    drafts = posts(product, lines)
    editor.check_copy(product, lines, drafts)
    from backend.photo_video import narrate
    story = bool(product.get("story"))
    clips, rate = narrate(lines, "am_michael" if story else "af_heart", .97 if story else 1.0,
                          gemini_voice="Charon" if story else None)
    fontfile = os.getenv("TRAFFICLIFT_FONT") or ("C:/Windows/Fonts/arial.ttf" if os.name == "nt" else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    timeline, tracks = [], []
    for i, (line, clip, img) in enumerate(zip(lines, clips, images)):
        duration = math.ceil((len(clip)/rate + (.95 if i == 3 else .38))*25)/25
        track = np.zeros(round(duration*rate), dtype=np.float32)
        start = round(.09*rate)
        track[start:start+len(clip)] = clip
        tracks.append(track)
        # TikTok, Reels and Shorts cover the bottom ~25% and the right edge with their own
        # buttons and caption (owner's report, 20 Dec 2026), so every word stays inside the
        # safe area: nothing below y=1450 and nothing right of x=980.
        with Image.open(img) as source:
            art = ImageOps.contain(source.convert("RGB"), editor.ART_BOX)
        canvas = Image.new("RGB", (1080, 1920), "#f8f1e7")
        draw = ImageDraw.Draw(canvas)
        font = ImageFont.truetype(fontfile, 48)
        header = textwrap.fill(product["name"], 30)
        draw.multiline_text((517, 200), header, font=font, fill="#24433b", anchor="mm", align="center")
        draw_site(draw, fontfile, 517, 318, big=(i == len(lines) - 1))
        if product.get("photo_first") == "couples":
            draw.text((517, 108), "STOCK PHOTO • FICTIONAL SAMPLE",
                      font=ImageFont.truetype(fontfile, 32), fill="#24433b", anchor="mm")
            if i == 3:
                draw.text((517, 1125), "Preview free • $3.99 to print",
                          font=ImageFont.truetype(fontfile, 42), fill="#24433b", anchor="mm")
        elif product.get("photo_first") == "approved" and i == 0:
            draw.text((517, 108), "ILLUSTRATIVE PHOTO",
                      font=ImageFont.truetype(fontfile, 32), fill="#24433b", anchor="mm")
        canvas.paste(art, editor.art_corner(art))
        caption = textwrap.fill(line, 32, break_long_words=True)
        while True:
            box = draw.multiline_textbbox((0,0), caption, font=font, spacing=9)
            if box[2]-box[0] <= 820 and box[3]-box[1] <= 230:
                break
            font = ImageFont.truetype(fontfile, font.size-2)
        draw.rounded_rectangle((54,1180,980,1440), radius=28, fill="#24433b")
        draw.multiline_text((517,1310), caption, font=font, fill="white", anchor="mm", align="center", spacing=9)
        if i == 0 and 770 + art.height//2 < 1110:     # a tall picture leaves no room for the cue: never print over the picture
            draw.text((517, 1140), short["cover_text"], font=font, fill="#24433b", anchor="mm")
        canvas.save(directory/f"scene{i}.jpg", quality=89)
        timeline.extend([f"file scene{i}.jpg", f"duration {duration}"])
    timeline.append("file scene3.jpg")
    (directory/"frames").write_text("\n".join(timeline))
    audio = np.concatenate(tracks)
    sf.write(directory/"voice.wav", audio, rate)
    check_narration_audio(directory/"voice.wav")
    seconds = len(audio)/rate
    def encode():
        # Same small encoder settings as the stock videos: the site and ffmpeg share 512 MB.
        from backend.stock_video import LEAN_X264, release_memory
        release_memory()
        subprocess.run(["ffmpeg","-v","error","-y","-f","concat","-safe","0","-i","frames","-i","voice.wav",
                        "-vf","fps=25,scale=in_range=full:out_range=tv,format=yuv420p","-t",str(seconds),"-color_range","tv","-pix_fmt","yuv420p","-c:v","libx264",*LEAN_X264,"-preset","veryfast",
                        "-c:a","aac","-aac_pns","0","-b:a","192k","-movflags","+faststart","video.mp4"], cwd=directory, check=True, timeout=300)
        repair_muxed_narration(directory, rate, seconds)
    def inspect():
        check_video(directory/"video.mp4", seconds)
        # Check decoded audio after muxing, including the closing section.
        subprocess.run(["ffmpeg","-v","error","-y","-i","video.mp4","-ss",str(sum(len(t) for t in tracks[:-1])/rate),
                        "-vn","-ac","1","closing.wav"],cwd=directory,check=True,timeout=45)
        check_narration_audio(directory/"closing.wav")
        frames = editor.review_frames(directory, images, [round(len(t)*25/rate) for t in tracks])
        scenes = editor.review_speech(directory, tracks, rate)
        return frames, scenes
    encode()
    try:
        frames, scenes = inspect()
    except (editor.EditorialHold, ValueError):
        # Rebuild the candidate once from the original art and speech, then run
        # every check again. No regeneration, new claims or provider charges.
        encode()
        frames, scenes = inspect()
    with zipfile.ZipFile(directory/"campaign.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(directory/"video.mp4", "video.mp4")
        archive.write(directory/"scene0.jpg", "cover-frame.jpg")
        archive.writestr("youtube-shorts-plan.json", json.dumps(short, ensure_ascii=False, indent=2))
        for platform, copy in drafts.items():
            archive.writestr(f"{platform}.txt", copy)
    (directory/"shorts.json").write_text(json.dumps(short), encoding="utf-8")
    editor.receipt(directory, frames, scenes)
    for name in ["voice.wav","closing.wav","frames",*(f"scene{i}.jpg" for i in range(4))]:
        (directory/name).unlink()
