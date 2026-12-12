"""Book and product campaigns using local narration and owner-supplied artwork."""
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
    ("Who makes you smile before they even say hello?", "Write their name here."),
    ("What would you write after these words?", "Something that makes me smile is…"),
    ("Which Christmas memory would you put on paper?", "Start with someone who makes you smile."),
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
        ("What do you give the person who already has everything?", "Has everything?"),
        ("What was the world doing the day you were born?", "The day you were born"),
        ("Still need a gift for Grandpa?", "Gift for Grandpa?"),
        ("Who do you know with a big birthday coming up?", "Big birthday?"),
        ("A gift you print at home. No shipping to wait for.", "No shipping"),
        ("What was happening the day your mom was born?", "For Mom"),
        ("Looking for a gift that is about them, not just for them?", "About them"),
        ("Tired of giving gift cards?", "Not a gift card"),
        ("Someone turning fifty, sixty or seventy this year?", "Milestone birthday?"),
        ("Running late on a gift?", "Running late?"),
        ("Who do you know that would love What Happened on the Day I Was Born?", "Tag someone"),
        ("What would the front page say the day you were born?", "Your front page"),
    ],
    "comic book creator": [
        ("What if your kid was the hero of the comic book?", "Your kid, the hero"),
        ("Skip one toy this year. Make them the hero instead.", "Skip one toy"),
        ("Which kid in your family would love to be a superhero?", "Tag someone"),
        ("A gift with their own face in the story.", "Their face inside"),
        ("Still need a gift for a grandchild?", "For a grandchild?"),
        ("Too late to ship a gift? This one prints at home.", "Prints at home"),
        ("Does your kid already have every toy?", "Has every toy?"),
        ("What superhero would your child be?", "Which hero?"),
        ("Looking for a gift you cannot find in a store?", "Not in stores"),
        ("Your child's photo, turned into a superhero comic.", "From one photo"),
        ("Got a comic book fan in the family?", "Comic fan?"),
        ("A birthday coming up for a kid who loves heroes?", "Hero birthday?"),
    ],
}


def buyer_openings(product):
    return BUYER_OPENINGS.get(str(product.get("name", "")).strip().casefold(), [])


def own_hooks(product):
    """The spoken openings this product brings: the ones saved with it, or the ones written for its buyer."""
    return product.get("hooks") or [hook for hook, _ in buyer_openings(product)]


def plan(product, index, holiday=False):
    name = product["name"]
    if holiday:
        hook, answer = HOLIDAY_HOOKS[index]
        middle = "Color a Christmas scene, then turn to the facing page and make the memory yours."
        ending = "Give someone a place for their memories. Find A Season for Everyone on Amazon."
    else:
        # A product may bring its own openings, written for its buyer; they take turns.
        own = own_hooks(product)
        hook = own[index % len(own)] if own else PRODUCT_HOOKS[index].format(name=name)
        answer = product["feature"]
        middle = product.get("prompt") or "Here's a closer look."
        ending = f"Take a look at {name} through the product link."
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
    disclosure = "I earn a commission through this link. " if product["affiliate"] else ""
    description = f"{disclosure}{name} — {product['feature'].rstrip('.')}.\n{lines[-1]}\n{offer(product)}{product['destination']}"
    return {"format": "Product Reel", "title": title, "cover_text": cover, "hook": lines[0],
            "narration": lines, "description": description}


def posts(product, lines):
    name, link = product["name"], offer(product) + product["destination"]
    hook, detail = lines[0], product["feature"].rstrip(".")
    disclosure = "I earn a commission through this link. " if product["affiliate"] else ""
    short = shorts_package(product, lines)
    if product.get("story"):
        copy = short["title"] + "\n\n" + short["description"]
        return {network: copy for network in ("youtube-shorts", "instagram-reels", "tiktok", "facebook-reels", "linkedin")}
    return {
        "youtube-shorts": short["title"] + "\n\n" + short["description"],
        "instagram-reels": f"{hook}\n\n{disclosure}A closer look inside {name}. {detail.capitalize()}.\n{link}",
        "tiktok": f"{disclosure}{hook} {name} • {detail}.\n{link}",
        "facebook-reels": f"{disclosure}{hook}\n\nTake a closer look at {name} in this reel. {lines[-1]}\n{link}",
        "linkedin": f"{disclosure}One detail worth a closer look in {name} is {detail}. This short demonstration shows it in context.\n{link}",
    }


def render_campaign(directory, product, images, lines):
    import numpy as np
    import onnxruntime as ort
    import soundfile as sf
    from kokoro_onnx import Kokoro
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    from backend.photo_video import dependencies, check_video, check_narration_audio
    from backend import campaign_editor as editor
    short = shorts_package(product, lines)
    drafts = posts(product, lines)
    editor.check_copy(product, lines, drafts)
    model, voices = dependencies()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    engine = Kokoro.from_session(ort.InferenceSession(str(model), sess_options=options,
                                 providers=["CPUExecutionProvider"]), str(voices))
    clips = []
    for line in lines:
        audio, rate = engine.create(line, voice="am_michael" if product.get("story") else "af_heart", speed=.97 if product.get("story") else 1.0, lang="en-us")
        clips.append(audio)
    del engine
    fontfile = os.getenv("TRAFFICLIFT_FONT") or ("C:/Windows/Fonts/arial.ttf" if os.name == "nt" else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    timeline, tracks = [], []
    for i, (line, clip, img) in enumerate(zip(lines, clips, images)):
        duration = math.ceil((len(clip)/rate + (.95 if i == 3 else .38))*25)/25
        track = np.zeros(round(duration*rate), dtype=np.float32)
        start = round(.09*rate)
        track[start:start+len(clip)] = clip
        tracks.append(track)
        with Image.open(img) as source:
            art = ImageOps.contain(source.convert("RGB"), (930, 1120))
        canvas = Image.new("RGB", (1080, 1920), "#f8f1e7")
        draw = ImageDraw.Draw(canvas)
        font = ImageFont.truetype(fontfile, 48)
        header = textwrap.fill(product["name"], 30)
        draw.multiline_text((520, 188), header, font=font, fill="#24433b", anchor="mm", align="center")
        canvas.paste(art, ((1080-art.width)//2, 805-art.height//2))
        caption = textwrap.fill(line, 34, break_long_words=True)
        while True:
            box = draw.multiline_textbbox((0,0), caption, font=font, spacing=9)
            if box[2]-box[0] <= 875 and box[3]-box[1] <= 290:
                break
            font = ImageFont.truetype(fontfile, font.size-2)
        draw.rounded_rectangle((54,1400,984,1730), radius=28, fill="#24433b")
        draw.multiline_text((519,1565), caption, font=font, fill="white", anchor="mm", align="center", spacing=9)
        if i == 0 and 805 + art.height//2 < 1275:     # a tall picture leaves no room for the cue: never print over the picture
            draw.text((519, 1310), short["cover_text"], font=font, fill="#24433b", anchor="mm")
        canvas.save(directory/f"scene{i}.jpg", quality=89)
        timeline.extend([f"file scene{i}.jpg", f"duration {duration}"])
    timeline.append("file scene3.jpg")
    (directory/"frames").write_text("\n".join(timeline))
    audio = np.concatenate(tracks)
    sf.write(directory/"voice.wav", audio, rate)
    check_narration_audio(directory/"voice.wav")
    seconds = len(audio)/rate
    def encode():
        subprocess.run(["ffmpeg","-v","error","-y","-f","concat","-safe","0","-i","frames","-i","voice.wav",
                        "-vf","fps=25,scale=in_range=full:out_range=tv,format=yuv420p","-t",str(seconds),"-color_range","tv","-pix_fmt","yuv420p","-c:v","libx264","-threads","2","-preset","veryfast",
                        "-c:a","aac","-movflags","+faststart","video.mp4"], cwd=directory, check=True, timeout=300)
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
