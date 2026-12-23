"""Owner-only Podcast: one audio file in, a podcast everywhere out.

The owner uploads an episode (for example a Google NotebookLM Audio Overview, saved as .m4a, .wav or
.mp3). TrafficLift turns it into a podcast MP3 and then, each only when the owner presses its button:

* Podcast feed   - the episode goes into this site's public podcast feed (/podcast/feed.xml). That one
                   address is what Spotify and Apple Podcasts are given once; after that they pick up new
                   episodes by themselves. The same episodes play on the public Listen page (/podcast).
* Website        - a post on keepitrealnow.com with a play button, through the same TrafficLift plugin
                   and website key the Blog Writer uses.
* YouTube        - the whole episode as a normal YouTube video (the show cover with the episode title over
                   the sound), through the same encrypted, deduplicating upload queue as every other upload.
* Short clips    - three moments under a minute, picked by Gemini when GEMINI_API_KEY is set (otherwise
                   spread evenly), made into 9:16 videos with a moving sound wave. The owner watches each
                   one first; a clip is posted only when the owner presses Post (YouTube Shorts, plus
                   TikTok, Pinterest and X through Buffer when it is connected).

Nothing here posts on its own. AI-made voices are said plainly in every description when the owner
ticks that box (on by default, because NotebookLM voices are AI-made).
"""
from __future__ import annotations

import base64
import datetime
import email.utils
import hashlib
import html
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import textwrap
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Literal

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

from backend import photo_video_api as studio
from backend.social_exports_api import _ffmpeg

router = APIRouter()
log = logging.getLogger(__name__)
work = threading.Lock()          # one heavy sound or video job at a time: the server has little CPU
running = set()                  # (episode_id, kind) jobs alive in this process; a restart empties it
LEAN = ("-threads", "1", "-x264-params", "rc-lookahead=10")   # keeps x264 well under the server's 512 MB

SITE = "https://keepitrealnow.com"
SIGNUP = SITE + "/#free-email-updates"
MAX_UPLOAD = 300 * 1024 * 1024
MIN_SECONDS, MAX_SECONDS = 30, 3 * 3600
CLIPS, CLIP_MIN, CLIP_MAX = 3, 20, 58
AI_LINE = "The hosts' voices in this episode are AI-generated."
CATEGORIES = ["Health & Fitness", "Education", "Kids & Family", "Business", "Society & Culture", "Self-Improvement"]
APPLE_SUB = {"Self-Improvement": ("Education", "Self-Improvement")}  # Apple lists it under Education
DEFAULT_SHOW = {
    "title": "Keep It Real Now Podcast",
    "author": "Lonnie Brown",
    "email": "info@automatedmediagroup.com",
    "description": ("Plain talk on health, family and getting ahead, from Lonnie Brown of Keep It Real Now. "
                    "Each episode digs into one question people ask, with what the research says and what you "
                    "can do about it this week."),
    "category": "Health & Fitness",
    "spotify": "",
    "apple": "",
    "cover": "0",
}


# ---------------------------------------------------------------- storage

def root():
    folder = studio.storage() / "podcast"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def database():
    db = sqlite3.connect(root() / "podcast.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS show (key TEXT PRIMARY KEY, value TEXT)")
    db.execute("""CREATE TABLE IF NOT EXISTS episodes (
        id TEXT PRIMARY KEY, n INTEGER, title TEXT, description TEXT, ai_voices INTEGER DEFAULT 1,
        made REAL, status TEXT, problem TEXT DEFAULT '', seconds REAL DEFAULT 0, bytes INTEGER DEFAULT 0,
        published TEXT DEFAULT '', website TEXT DEFAULT '', video TEXT DEFAULT '', youtube TEXT DEFAULT '',
        clips TEXT DEFAULT '[]')""")
    return db


def show(db):
    found = dict(DEFAULT_SHOW)
    found.update({row["key"]: row["value"] for row in db.execute("SELECT key, value FROM show")})
    return found


def folder(episode_id):
    path = root() / episode_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def find(db, episode_id):
    if not re.fullmatch(r"[0-9a-f]{32}", episode_id or ""):
        raise HTTPException(404, "That episode is not here.")
    row = db.execute("SELECT * FROM episodes WHERE id=?", (episode_id,)).fetchone()
    if not row:
        raise HTTPException(404, "That episode is not here.")
    return row


def update(episode_id, **values):
    with closing(database()) as db, db:
        db.execute("UPDATE episodes SET %s WHERE id=?" % ", ".join(k + "=?" for k in values),
                   (*values.values(), episode_id))


def site():
    return (os.getenv("TRAFFICLIFT_PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL")
            or "https://trafficlift-pro.onrender.com").rstrip("/")


def slug(text, limit=7):
    return "-".join(re.findall(r"[a-z0-9]+", text.lower())[:limit]) or "episode"


def minutes(seconds):
    seconds = int(round(seconds or 0))
    return "%d:%02d:%02d" % (seconds // 3600, seconds % 3600 // 60, seconds % 60) if seconds >= 3600 \
        else "%d:%02d" % (seconds // 60, seconds % 60)


def probe_seconds(path):
    ffprobe = Path(_ffmpeg()).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
    command = str(ffprobe) if ffprobe.exists() else (shutil.which("ffprobe") or "ffprobe")
    result = subprocess.run([command, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                            capture_output=True, text=True, timeout=60, check=True)
    return float(json.loads(result.stdout)["format"]["duration"])


def run(*args, timeout=3600):
    subprocess.run([_ffmpeg(), "-y", "-v", "error", *map(str, args)], check=True, timeout=timeout,
                   capture_output=True)


# ---------------------------------------------------------------- pictures

def font(size, bold=True):
    from PIL import ImageFont
    names = ("DejaVuSans-Bold.ttf", "arialbd.ttf") if bold else ("DejaVuSans.ttf", "arial.ttf")
    for path in (os.getenv("TRAFFICLIFT_FONT"), "/usr/share/fonts/truetype/dejavu/" + names[0],
                 "C:/Windows/Fonts/" + names[1]):
        if path and os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def fit_lines(draw, text, size, width, most, bold=True):
    """Wrap text to the width, shrinking the type until it fits in at most `most` lines."""
    while size > 18:
        face = font(size, bold)
        chars = max(8, int(width / (size * 0.56)))
        lines = textwrap.wrap(text, chars)
        if len(lines) <= most and all(draw.textlength(line, font=face) <= width for line in lines):
            return face, lines
        size -= 4
    face = font(size, bold)
    return face, textwrap.wrap(text, max(8, int(width / (size * 0.56))))[:most]


def made_cover(title, author):
    """The show cover when the owner has not uploaded one: 3000 x 3000, the size Apple and Spotify want."""
    from PIL import Image, ImageDraw
    side = 3000
    image = Image.new("RGB", (side, side), "#14513f")
    draw = ImageDraw.Draw(image)
    for ring, shade in ((1300, "#1b6450"), (1000, "#21755d"), (700, "#2a866b")):
        draw.ellipse((side - ring // 2 - 400, -ring // 2 + 300, side + ring // 2 - 400, ring // 2 + 300), outline=shade, width=60)
    # A simple microphone.
    draw.rounded_rectangle((1300, 420, 1700, 1100), radius=200, fill="#f6f4ec")
    draw.arc((1150, 700, 1850, 1300), 0, 180, fill="#f6f4ec", width=60)
    draw.rectangle((1470, 1290, 1530, 1480), fill="#f6f4ec")
    draw.rounded_rectangle((1250, 1460, 1750, 1520), radius=30, fill="#f6f4ec")
    face, lines = fit_lines(draw, title.upper(), 300, 2600, 3)
    y = 1700
    for line in lines:
        draw.text((side // 2, y), line, font=face, fill="#ffffff", anchor="ma")
        y += int(face.size * 1.15)
    draw.text((side // 2, y + 60), "with " + author, font=font(150, False), fill="#f3dfa6", anchor="ma")
    return image


def cover_path():
    path = root() / "cover.jpg"
    if not path.exists():
        with closing(database()) as fresh:
            details = show(fresh)
        made_cover(details["title"], details["author"]).save(path, "JPEG", quality=90)
    return path


def frame(size, episode_title, show_title, footer):
    """One still picture for a video: the cover, the episode title and where to find the rest."""
    from PIL import Image, ImageDraw
    width, height = size
    image = Image.new("RGB", size, "#10241f")
    draw = ImageDraw.Draw(image)
    cover = Image.open(cover_path()).convert("RGB")
    if width > height:                                   # full episode, 16:9
        art = cover.resize((height - 120, height - 120))
        image.paste(art, (60, 60))
        left, room = height + 10, width - height - 70
        draw.text((left, 90), show_title, font=font(34), fill="#f3dfa6")
        face, lines = fit_lines(draw, episode_title, 64, room, 5)
        y = 160
        for line in lines:
            draw.text((left, y), line, font=face, fill="#ffffff")
            y += int(face.size * 1.2)
        face, lines = fit_lines(draw, footer, 30, room, 2, bold=False)
        for i, line in enumerate(lines):
            draw.text((left, height - 130 + i * int(face.size * 1.3)), line, font=face, fill="#cfe6d6")
    else:                                                # a short clip, 9:16
        art = cover.resize((760, 760))
        image.paste(art, ((width - 760) // 2, 150))
        face, lines = fit_lines(draw, episode_title, 82, width - 120, 4)
        y = 990
        for line in lines:
            draw.text((width // 2, y), line, font=face, fill="#ffffff", anchor="ma")
            y += int(face.size * 1.18)
        draw.text((width // 2, height - 210), footer, font=font(44, False), fill="#f3dfa6", anchor="ma")
    return image


# ---------------------------------------------------------------- background work

def background(target, *args, kind=""):
    key = (args[0], kind) if kind else None
    if key:
        running.add(key)

    def job():
        try:
            with work:
                target(*args)
        finally:
            if key:
                running.discard(key)
    threading.Thread(target=job, daemon=True).start()


def stuck(episode_id, kind):
    """True when the database says a job is being made but no job is alive (the server restarted mid-job)."""
    return (episode_id, kind) not in running


def convert(episode_id, source):
    """Any sound file into a podcast MP3 (mono, 96k: clear speech at a small size)."""
    out = folder(episode_id) / "episode.mp3"
    try:
        seconds = probe_seconds(source)
        if not MIN_SECONDS <= seconds <= MAX_SECONDS:
            raise ValueError("length")
        with closing(database()) as db:
            row = find(db, episode_id)
            details = show(db)
        run("-i", source, "-vn", "-map_metadata", "-1", "-ac", "1", "-ar", "44100", "-b:a", "96k",
            "-metadata", "title=" + row["title"], "-metadata", "artist=" + details["author"],
            "-metadata", "album=" + details["title"], "-id3v2_version", "3", out)
        update(episode_id, status="ready", problem="", seconds=probe_seconds(out), bytes=out.stat().st_size)
    except ValueError:
        update(episode_id, status="failed", problem="The episode must be between 30 seconds and 3 hours long.")
    except Exception:
        log.exception("Podcast episode could not be converted")
        update(episode_id, status="failed", problem="That file could not be read as sound. Try the .m4a or .mp3 download.")
    finally:
        Path(source).unlink(missing_ok=True)


def make_video(episode_id):
    """The whole episode as a 16:9 YouTube video: one still picture over the sound (light on the server)."""
    path = folder(episode_id)
    try:
        with closing(database()) as db:
            row = find(db, episode_id)
            details = show(db)
        frame((1280, 720), row["title"], details["title"], "Full episode notes & more: keepitrealnow.com"
              ).save(path / "video.png")
        temporary = path / "video.part.mp4"
        run("-loop", "1", "-framerate", "2", "-i", path / "video.png", "-i", path / "episode.mp3",
            "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "28", "-r", "2", *LEAN,
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", temporary,
            timeout=4 * 3600)
        temporary.replace(path / "video.mp4")
        update(episode_id, video="ready")
    except Exception:
        log.exception("Podcast video could not be made")
        update(episode_id, video="failed")


def gemini_moments(path, seconds, title):
    """Ask Gemini for the three most gripping moments. None when there is no key or the answer is unusable."""
    from backend import gemini_media
    if not gemini_media.key():
        return None
    small = path / "for-gemini.mp3"
    try:
        run("-i", path / "episode.mp3", "-ac", "1", "-ar", "16000", "-b:a", "24k", small)
        if small.stat().st_size > 14 * 1024 * 1024:
            return None
        prompt = (
            "This is a podcast episode called %r, %d seconds long. Pick the %d best moments to post as short "
            "vertical clips on YouTube Shorts and TikTok: each one must make sense on its own, start at the "
            "beginning of a sentence, hook a scroller in the first 3 seconds, and be %d to %d seconds long. "
            "The moments must not overlap. For each, write a headline of at most 60 characters that makes "
            "people want to hear it (no hashtags, no emoji, nothing the clip does not say), and a 1-2 sentence "
            "caption for the post. Answer only with JSON: "
            '{"moments":[{"start":0,"end":0,"headline":"","caption":""}]}'
        ) % (title, seconds, CLIPS, CLIP_MIN + 10, CLIP_MAX)
        body = {"contents": [{"parts": [
            {"inline_data": {"mime_type": "audio/mpeg", "data": base64.b64encode(small.read_bytes()).decode()}},
            {"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4}}
        model = os.getenv("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite")   # 2.5-flash was retired for new users
        reply = requests.post("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % model,
                              json=body, timeout=300, headers={"x-goog-api-key": gemini_media.key()})
        if reply.status_code != 200:
            log.warning("Gemini moments answered %s: %s", reply.status_code, reply.text[:200])
            return None
        text = reply.json()["candidates"][0]["content"]["parts"][0]["text"]
        return clean_moments(json.loads(text).get("moments") or [], seconds)
    except Exception:
        log.exception("Gemini could not pick the clip moments")
        return None
    finally:
        small.unlink(missing_ok=True)


def clean_moments(found, seconds):
    """Keep only usable, non-overlapping moments inside the episode, each 20-58 seconds long."""
    kept = []
    for item in found:
        try:
            start, end = float(item["start"]), float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        headline = " ".join(str(item.get("headline") or "").split())[:70]
        caption = " ".join(str(item.get("caption") or "").split())[:400]
        end = min(end, start + CLIP_MAX, seconds)
        if start < 0 or end - start < CLIP_MIN or not headline:
            continue
        if any(start < other["end"] and other["start"] < end for other in kept):
            continue
        kept.append({"start": round(start, 1), "end": round(end, 1), "headline": headline, "caption": caption or headline})
        if len(kept) == CLIPS:
            break
    return sorted(kept, key=lambda item: item["start"]) or None


def even_moments(seconds, title):
    """Without Gemini: three 45-second stretches spread through the episode."""
    length = min(45, max(CLIP_MIN, seconds / 4))
    picks = []
    for share in (0.15, 0.45, 0.75):
        start = max(0, min(seconds * share, seconds - length))
        picks.append({"start": round(start, 1), "end": round(start + length, 1), "headline": title[:70],
                      "caption": "A moment from this week's episode: " + title})
    return clean_moments(picks, seconds) or []


def make_clips(episode_id):
    path = folder(episode_id)
    with closing(database()) as db:
        row = find(db, episode_id)
    moments = gemini_moments(path, row["seconds"], row["title"]) or even_moments(row["seconds"], row["title"])
    clips = []
    for n, moment in enumerate(moments, 1):
        clip = dict(moment, n=n, state="making", youtube="", buffer=[])
        try:
            still = path / ("clip-%d.png" % n)
            frame((1080, 1920), moment["headline"], "", "Full episode: keepitrealnow.com").save(still)
            temporary = path / ("clip-%d.part.mp4" % n)
            length = moment["end"] - moment["start"]
            run("-loop", "1", "-framerate", "30", "-i", still,
                "-ss", moment["start"], "-t", length, "-i", path / "episode.mp3",
                "-filter_complex",
                "[1:a]asplit[w][a];[w]showwaves=s=960x260:mode=cline:rate=30:colors=0xf3dfa6:scale=sqrt[wave];"
                "[0:v][wave]overlay=(W-w)/2:1460:shortest=1,format=yuv420p[v];"
                "[a]afade=t=in:d=0.3,afade=t=out:st=%.2f:d=0.6[aud]" % max(0, length - 0.6),
                "-map", "[v]", "-map", "[aud]", "-t", length, "-r", "30", "-c:v", "libx264", "-preset", "veryfast", *LEAN,
                "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-movflags", "+faststart", temporary,
                timeout=1800)
            temporary.replace(path / ("clip-%d.mp4" % n))
            still.unlink(missing_ok=True)
            clip["state"] = "ready"
        except Exception:
            log.exception("Podcast clip could not be made")
            clip["state"] = "failed"
        clips.append(clip)
        update(episode_id, clips=json.dumps(clips + [{"n": 0, "state": "making"}]))
    update(episode_id, clips=json.dumps(clips or [{"n": 0, "state": "failed"}]))


# ---------------------------------------------------------------- owner pages and actions

class Show(BaseModel):
    title: str = Field(min_length=3, max_length=100)
    author: str = Field(min_length=2, max_length=80)
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$", max_length=120)
    description: str = Field(min_length=20, max_length=3500)
    category: Literal[tuple(CATEGORIES)]  # type: ignore[valid-type]
    spotify: str = Field(default="", pattern=r"^(|https://open\.spotify\.com/\S+)$", max_length=300)
    apple: str = Field(default="", pattern=r"^(|https://podcasts\.apple\.com/\S+)$", max_length=300)


class Episode(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    description: str = Field(min_length=20, max_length=3500)
    ai_voices: bool = True


class Channel(BaseModel):
    channel: Literal["owner", "tips"] = "tips"
    confirm: Literal[True]
    again: bool = False     # post once more (e.g. YouTube removed the first upload), to the chosen channel


def owner_view(row):
    data = {key: row[key] for key in ("id", "n", "title", "description", "ai_voices", "status", "problem",
                                      "seconds", "published", "website", "video")}
    data["length"] = minutes(row["seconds"])
    if data["video"] == "making" and stuck(row["id"], "video"):
        data["video"] = "failed"
    data["clips"] = json.loads(row["clips"] or "[]")
    if any(clip.get("state") == "making" for clip in data["clips"]) and stuck(row["id"], "clips"):
        for clip in data["clips"]:
            if clip.get("state") == "making":
                clip["state"] = "failed"
    data["youtube"] = youtube_state(row["youtube"])
    for clip in data["clips"]:
        clip["youtube"] = youtube_state(clip.get("youtube"))
    return data


def youtube_state(job_id):
    if not job_id:
        return None
    try:
        from backend import publishing_store as store
        job = next((job for job in store.jobs() if job["id"] == job_id), None)
    except Exception:
        job = None
    if not job:
        return {"state": "queued"}
    return {"state": job.get("state", ""), "video_id": job.get("video_id", ""), "message": job.get("message", "")}


def youtube_channels():
    from backend import youtube_publisher as youtube
    found = {}
    if not youtube.configured():
        return found
    for slot, label in (("tips", "For Your Good Health (tips channel)"), ("owner", "Main channel")):
        try:
            connection = youtube.credentials(slot=slot)
        except HTTPException:
            continue
        if connection.get("channel_id"):
            found[slot] = label
    return found


def overview():
    from backend import blog_writer, buffer_publisher
    with closing(database()) as db:
        details = show(db)
        rows = db.execute("SELECT * FROM episodes ORDER BY made DESC").fetchall()
    try:
        buffer_ready = buffer_publisher.ready()
    except Exception:
        buffer_ready = False
    return {"show": details, "episodes": [owner_view(row) for row in rows],
            "feed": site() + "/podcast/feed.xml", "listen": site() + "/podcast",
            "cover": site() + "/podcast/cover.jpg?v=" + details["cover"],
            "website_ready": bool(blog_writer.website_key()), "buffer_ready": buffer_ready,
            "youtube": youtube_channels()}


@router.get("/podcast-studio")
def page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "podcast.html", headers={"Cache-Control": "no-store"})


@router.get("/api/v1/podcast")
def read(request: Request):
    studio.video_guard(request)
    return overview()


@router.post("/api/v1/podcast/show")
def save_show(payload: Show, request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        renamed = show(db)["title"] != payload.title or show(db)["author"] != payload.author
        for key, value in payload.model_dump().items():
            db.execute("INSERT INTO show VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        custom = (root() / "cover-custom.flag").exists()
        if renamed and not custom:
            (root() / "cover.jpg").unlink(missing_ok=True)
            db.execute("INSERT INTO show VALUES ('cover',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (str(int(time.time())),))
    return overview()


@router.put("/api/v1/podcast/cover")
async def upload_cover(request: Request):
    studio.video_guard(request)
    from io import BytesIO
    from PIL import Image, ImageOps
    data = await request.body()
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(413, "That picture is too big. Use one under 25 MB.")
    try:
        image = ImageOps.exif_transpose(Image.open(BytesIO(data))).convert("RGB")
    except Exception:
        raise HTTPException(415, "Choose a JPG or PNG picture.")
    if min(image.size) < 1400:
        raise HTTPException(422, "Spotify and Apple need a square cover at least 1400 pixels wide. This one is %d x %d." % image.size)
    ImageOps.fit(image, (3000, 3000)).save(root() / "cover.jpg", "JPEG", quality=90)
    (root() / "cover-custom.flag").write_text("1")
    with closing(database()) as db, db:
        db.execute("INSERT INTO show VALUES ('cover',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (str(int(time.time())),))
    return overview()


@router.post("/api/v1/podcast/episodes")
def new_episode(payload: Episode, request: Request):
    studio.video_guard(request)
    episode_id = uuid.uuid4().hex
    with closing(database()) as db, db:
        n = (db.execute("SELECT MAX(n) FROM episodes").fetchone()[0] or 0) + 1
        db.execute("INSERT INTO episodes (id, n, title, description, ai_voices, made, status) VALUES (?,?,?,?,?,?,'waiting')",
                   (episode_id, n, payload.title, payload.description, int(payload.ai_voices), time.time()))
    return {"id": episode_id}


@router.put("/api/v1/podcast/episodes/{episode_id}/sound")
async def upload_sound(episode_id: str, request: Request):
    studio.video_guard(request)
    with closing(database()) as db:
        row = find(db, episode_id)
    if row["status"] not in ("waiting", "failed"):
        raise HTTPException(409, "This episode already has its sound.")
    kind = request.headers.get("content-type", "").split(";")[0].lower()
    if not (kind.startswith("audio/") or kind in ("video/mp4", "application/octet-stream")):
        raise HTTPException(415, "Choose a sound file (.m4a, .mp3 or .wav).")
    source = folder(episode_id) / ("upload-" + uuid.uuid4().hex)
    size = 0
    try:
        with source.open("wb") as output:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, "That file is bigger than 300 MB.")
                output.write(chunk)
    except HTTPException:
        source.unlink(missing_ok=True)
        raise
    if size < 10_000:
        source.unlink(missing_ok=True)
        raise HTTPException(422, "That file is empty or too small to be an episode.")
    update(episode_id, status="processing", problem="")
    background(convert, episode_id, source)
    return overview()


# ---------------------------------------------------------------- episode from a written script

SPEAKER_LINE = re.compile(r"^\s*\**\s*([A-Z][A-Za-z .'-]{0,30}?)\s*\**\s*:\s*\**\s*(.+)$")
VOICES = ("Charon", "Kore", "Puck", "Aoede")   # Gemini voices given to the hosts in the order they first speak
CHUNK_WORDS = 380                              # each Gemini call reads about this much, so no call runs too long


class Script(BaseModel):
    script: str = Field(min_length=200, max_length=60000)


def script_lines(text):
    """[(speaker, words), ...] from lines like 'DANA: Hello' or '**DANA:** Hello'. Headings and notes are skipped."""
    lines = []
    for raw in text.splitlines():
        found = SPEAKER_LINE.match(raw.replace("**", ""))
        if found and found.group(2).strip():
            lines.append((found.group(1).strip().title(), re.sub(r"[*_]+", "", found.group(2)).strip()))
    return lines


def script_chunks(lines):
    chunks, current, words = [], [], 0
    for speaker, said in lines:
        if current and words + len(said.split()) > CHUNK_WORDS:
            chunks.append(current)
            current, words = [], 0
        current.append((speaker, said))
        words += len(said.split())
    if current:
        chunks.append(current)
    return chunks


def speak_chunk(chunk, voices):
    """One stretch of the conversation as raw 24 kHz mono 16-bit sound from Gemini, or None."""
    from backend import gemini_media
    names = list(dict.fromkeys(speaker for speaker, _ in chunk))
    text = "\n".join("%s: %s" % line for line in chunk)
    prompt = ("Read this podcast conversation aloud. Sound like two friendly, relaxed podcast hosts talking "
              "naturally, warm and clear, at an easy pace:\n\n" + text)
    if len(names) == 1:
        speech = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voices[names[0]]}}}
    else:
        speech = {"multiSpeakerVoiceConfig": {"speakerVoiceConfigs": [
            {"speaker": name, "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voices[name]}}} for name in names]}}
    model = os.getenv("GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts")
    for _ in range(3):
        found = gemini_media._ask(model, {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {
            "responseModalities": ["AUDIO"], "speechConfig": speech}}, 300)
        if found and len(found[0]) > 48000:
            return found[0]
        time.sleep(5)
    return None


def make_from_script(episode_id, text):
    import wave
    path = folder(episode_id)
    try:
        lines = script_lines(text)
        speakers = list(dict.fromkeys(speaker for speaker, _ in lines))
        if not lines or len(speakers) > len(VOICES):
            raise ValueError("Write the script as lines like 'DANA: ...' with no more than four hosts.")
        voices = dict(zip(speakers, VOICES))
        chunks = script_chunks(lines)
        parts = []
        for number, chunk in enumerate(chunks, 1):
            update(episode_id, problem="Recording part %d of %d…" % (number, len(chunks)))
            pcm = speak_chunk(chunk, voices)
            if pcm is None:
                raise RuntimeError("Gemini did not return the voices for part %d." % number)
            part = path / ("part-%03d.wav" % number)
            with wave.open(str(part), "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(24000)
                out.writeframes(pcm + b"\x00\x00" * 12000)   # half a second between parts
            parts.append(part)
        listing = path / "parts.txt"
        listing.write_text("".join("file '%s'\n" % p.name for p in parts))
        joined = path / ("upload-" + uuid.uuid4().hex + ".wav")
        run("-f", "concat", "-safe", "0", "-i", listing, "-c", "copy", joined)
        for p in parts:
            p.unlink(missing_ok=True)
        listing.unlink(missing_ok=True)
        (path / "script.txt").write_text(text)
        update(episode_id, problem="")
        convert(episode_id, joined)
    except ValueError as exc:
        update(episode_id, status="failed", problem=str(exc))
    except Exception as exc:
        log.exception("Podcast episode could not be made from the script")
        update(episode_id, status="failed",
               problem=str(exc) if isinstance(exc, RuntimeError) else "The voices could not be made. Try again.")


@router.post("/api/v1/podcast/episodes/{episode_id}/script")
def episode_from_script(episode_id: str, payload: Script, request: Request):
    """Turn a written two-host script into the episode's sound with Gemini voices (uses the paid Gemini key)."""
    studio.video_guard(request)
    from backend import gemini_media
    if not gemini_media.key():
        raise HTTPException(409, "Add your Gemini key in Render first.")
    with closing(database()) as db:
        row = find(db, episode_id)
    if row["status"] not in ("waiting", "failed"):
        raise HTTPException(409, "This episode already has its sound.")
    if not script_lines(payload.script):
        raise HTTPException(422, "Write the script as lines like 'DANA: ...' and 'MARCUS: ...'.")
    update(episode_id, status="processing", problem="Getting ready to record…", ai_voices=1)
    background(make_from_script, episode_id, payload.script)
    return overview()


@router.post("/api/v1/podcast/episodes/{episode_id}")
def edit_episode(episode_id: str, payload: Episode, request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        find(db, episode_id)
        db.execute("UPDATE episodes SET title=?, description=?, ai_voices=? WHERE id=?",
                   (payload.title, payload.description, int(payload.ai_voices), episode_id))
    return overview()


@router.delete("/api/v1/podcast/episodes/{episode_id}")
def delete_episode(episode_id: str, request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        row = find(db, episode_id)
        if row["published"]:
            raise HTTPException(409, "This episode is in your podcast feed. Take it out of the feed first.")
        db.execute("DELETE FROM episodes WHERE id=?", (episode_id,))
    shutil.rmtree(root() / episode_id, ignore_errors=True)
    return overview()


def ready_row(episode_id):
    with closing(database()) as db:
        row = find(db, episode_id)
    if row["status"] != "ready":
        raise HTTPException(409, "The episode's sound is not ready yet.")
    return row


@router.post("/api/v1/podcast/episodes/{episode_id}/feed")
def to_feed(episode_id: str, request: Request):
    """Put the episode in the public feed and on the Listen page (Spotify and Apple follow the feed)."""
    studio.video_guard(request)
    ready_row(episode_id)
    with closing(database()) as db, db:
        db.execute("UPDATE episodes SET published=? WHERE id=? AND published=''",
                   (email.utils.format_datetime(datetime.datetime.now(datetime.timezone.utc)), episode_id))
    return overview()


@router.delete("/api/v1/podcast/episodes/{episode_id}/feed")
def out_of_feed(episode_id: str, request: Request):
    studio.video_guard(request)
    with closing(database()) as db, db:
        find(db, episode_id)
        db.execute("UPDATE episodes SET published='' WHERE id=?", (episode_id,))
    return overview()


def full_description(row, details, link=""):
    parts = [row["description"].strip()]
    if link:
        parts.append(link)
    parts.append("All episodes: %s/podcast" % site())
    if row["ai_voices"]:
        parts.append(AI_LINE)
    return "\n\n".join(parts)


@router.post("/api/v1/podcast/episodes/{episode_id}/website")
def to_website(episode_id: str, request: Request):
    """One post on keepitrealnow.com with a play button, the show notes and the ways to follow."""
    studio.video_guard(request)
    from backend import blog_writer
    key = blog_writer.website_key()
    if not key:
        raise HTTPException(503, "The website connection needs setup before TrafficLift can publish.")
    row = ready_row(episode_id)
    if row["website"]:
        raise HTTPException(409, "This episode is already on your website.")
    if not row["published"]:
        raise HTTPException(409, "Put the episode in your podcast feed first, so its sound can be played from the website.")
    with closing(database()) as db:
        details = show(db)
    audio = "%s/podcast/audio/%s.mp3" % (site(), episode_id)
    notes = "".join("<p>%s</p>" % html.escape(part) for part in row["description"].split("\n") if part.strip())
    follow = ['<li><a href="%s/podcast">Listen to every episode</a></li>' % site()]
    if details["spotify"]:
        follow.append('<li><a href="%s">Follow on Spotify</a></li>' % html.escape(details["spotify"]))
    if details["apple"]:
        follow.append('<li><a href="%s">Follow on Apple Podcasts</a></li>' % html.escape(details["apple"]))
    follow.append('<li><a href="%s/podcast/feed.xml">Podcast feed for any podcast app</a></li>' % site())
    content = (
        '<p><img src="%s/podcast/cover.jpg?v=%s" alt="%s cover" style="max-width:100%%;height:auto;border-radius:8px" '
        'width="600" height="600"></p>' % (site(), details["cover"], html.escape(details["title"]))
        + '<p><strong>Listen now (%s):</strong></p>' % minutes(row["seconds"])
        + '[audio mp3="%s" preload="none"][/audio]' % audio
        + "<h2>What this episode covers</h2>" + notes
        + "<h2>More ways to listen</h2><ul>%s</ul>" % "".join(follow)
        + ("<p><em>%s</em></p>" % html.escape(AI_LINE) if row["ai_voices"] else "")
        + '<h2>Never miss an episode</h2><p>New episodes go out by email first. '
          '<a href="%s">Get the free email updates</a> and you will hear about the next one as soon as it is out.</p>' % SIGNUP
        + '<p>Looking for more? <a href="%s/shop">See the books and guides in the shop</a>.</p>' % SITE)
    description = ("Podcast: " + row["description"].replace("\n", " "))[:158].rsplit(" ", 1)[0]
    try:
        response = requests.post(SITE + "/wp-json/trafficlift/v1/posts", headers={"X-TrafficLift-Key": key}, json={
            "title": "Podcast: " + row["title"], "slug": "podcast-" + slug(row["title"]),
            "description": description, "content": content, "image": 0}, timeout=30, allow_redirects=False)
        data = response.json() if response.status_code in (200, 201, 409) else {}
    except (requests.RequestException, ValueError):
        raise HTTPException(502, "The website did not answer. Nothing was published. Try again in a minute.")
    if response.status_code == 409:
        raise HTTPException(409, "The website already has a post at that address. Nothing was published.")
    url = str(data.get("link") or "")
    if response.status_code not in (200, 201) or not url.startswith(SITE + "/"):
        raise HTTPException(502, "The website refused the post. Nothing was published.")
    update(episode_id, website=url)
    return overview()


@router.post("/api/v1/podcast/episodes/{episode_id}/video")
def start_video(episode_id: str, request: Request):
    studio.video_guard(request)
    row = ready_row(episode_id)
    if row["video"] == "ready" or (row["video"] == "making" and not stuck(episode_id, "video")):
        raise HTTPException(409, "The YouTube video is already made." if row["video"] == "ready" else "The video is being made.")
    update(episode_id, video="making")
    background(make_video, episode_id, kind="video")
    return overview()


@router.post("/api/v1/podcast/episodes/{episode_id}/clips")
def start_clips(episode_id: str, request: Request):
    studio.video_guard(request)
    row = ready_row(episode_id)
    clips = json.loads(row["clips"] or "[]")
    if any(clip.get("youtube") or clip.get("buffer") for clip in clips):
        raise HTTPException(409, "Some clips are already posted. These clips stay as they are.")
    if any(clip.get("state") == "making" for clip in clips) and not stuck(episode_id, "clips"):
        raise HTTPException(409, "The clips are being made.")
    update(episode_id, clips=json.dumps([{"n": 0, "state": "making"}]))
    background(make_clips, episode_id, kind="clips")
    return overview()


def queue_youtube(source, episode_id, title, description, slot, short, identifier):
    """Copy a finished video into the encrypted upload queue for the chosen channel and approve it."""
    from backend import publishing_api, publishing_store as store, youtube_publisher as youtube
    try:
        connection = youtube.credentials(slot=slot)
    except HTTPException:
        raise HTTPException(409, "Connect that YouTube channel first.")
    if not connection.get("channel_id"):
        raise HTTPException(409, "Connect that YouTube channel first.")
    product = {"id": "podcast-" + episode_id[:12], "title": title[:100], "product_url": site() + "/podcast"}
    choice = publishing_api.CampaignShort(visibility="public", made_for_kids=False, synthetic_media=True, confirm=True)
    if short:
        return publishing_api.queue_short(source, product, title, description, site() + "/podcast", choice,
                                          "podcast", identifier, connection)["id"]
    with source.open("rb") as stream:
        media_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    media_root = studio.storage() / "publishing" / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    target = media_root / (media_hash + ".mp4")
    if not target.exists():
        try:
            os.link(source, target)     # the same file twice without using the disk twice (the disk is small)
        except OSError:
            shutil.copyfile(source, target)
    channel = connection["channel_id"]
    snapshot = {"source": "podcast", "campaign_id": identifier, "channel_id": channel, "title": title[:100],
                "description": description[:4900], "marketing_url": site() + "/podcast", "visibility": "public",
                "made_for_kids": False, "synthetic_media": True, "confirm_product_and_rights": True,
                "confirm_video_and_copy": True, "confirm_profile_link": True, "confirm_not_previously_posted": True,
                "product": product, "media_hash": media_hash,
                "technical": {"duration": probe_seconds(target), "width": 1280, "height": 720,
                              "video_codec": "h264", "audio_codec": "aac"},
                "channel_title": next((item["title"] for item in connection.get("channels", []) if item["id"] == channel), ""),
                "grant_id": connection["grant_id"]}
    media_id = hashlib.sha256((media_hash + product["id"]).encode()).hexdigest()
    store.put("media", media_id, {"id": media_id, "media_hash": media_hash, "size": target.stat().st_size,
                                  "product": product, "technical": snapshot["technical"]})
    review_hash = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    value = {"id": uuid.uuid4().hex, "platform": "youtube", "state": "review", "snapshot": snapshot,
             "review_hash": review_hash, "media_id": media_id, "events": [{"at": time.time(), "state": "review"}]}
    created = store.create_job(value, hashlib.sha256((media_hash + ":" + channel).encode()).hexdigest())
    if created["state"] == "review":
        created = store.approve(created["id"], created["review_hash"])
    return created["id"]


@router.post("/api/v1/podcast/episodes/{episode_id}/youtube")
def video_to_youtube(episode_id: str, payload: Channel, request: Request):
    studio.video_guard(request)
    row = ready_row(episode_id)
    if row["youtube"] and not payload.again:
        raise HTTPException(409, "This episode is already on its way to YouTube.")
    source = folder(episode_id) / "video.mp4"
    if row["video"] != "ready" or not source.exists():
        raise HTTPException(409, "Make the YouTube video first.")
    with closing(database()) as db:
        details = show(db)
    title = ("%s | %s" % (row["title"], details["title"]))[:100]
    link = row["website"] or ""
    job = queue_youtube(source, episode_id, title, full_description(row, details, link) + "\n\n#podcast",
                        payload.channel, False, episode_id)
    update(episode_id, youtube=job)
    return overview()


@router.get("/api/v1/podcast/episodes/{episode_id}/{name}")
def owner_file(episode_id: str, name: str, request: Request):
    """The owner's preview of the episode sound, the YouTube video and each clip."""
    studio.video_guard(request)
    if not re.fullmatch(r"episode\.mp3|video\.mp4|clip-[1-3]\.mp4", name):
        raise HTTPException(404, "Not found.")
    with closing(database()) as db:
        find(db, episode_id)
    path = root() / episode_id / name
    if not path.exists():
        raise HTTPException(404, "Not made yet.")
    return FileResponse(path, media_type="audio/mpeg" if name.endswith(".mp3") else "video/mp4",
                        headers={"Cache-Control": "no-store"})


class ClipPost(BaseModel):
    channel: Literal["owner", "tips"] = "tips"
    youtube: bool = True
    buffer: bool = True
    confirm: Literal[True]


@router.post("/api/v1/podcast/episodes/{episode_id}/clips/{n}/post")
def post_clip(episode_id: str, n: int, payload: ClipPost, request: Request):
    """Post one clip the owner has watched: a YouTube Short and, through Buffer, TikTok, Pinterest and X."""
    studio.video_guard(request)
    from backend import buffer_publisher as buffer
    row = ready_row(episode_id)
    clips = json.loads(row["clips"] or "[]")
    clip = next((item for item in clips if item.get("n") == n), None)
    source = root() / episode_id / ("clip-%d.mp4" % n)
    if not clip or clip.get("state") != "ready" or not source.exists():
        raise HTTPException(409, "That clip is not ready.")
    with closing(database()) as db:
        details = show(db)
    landing = row["website"] or site() + "/podcast"
    done = []
    if payload.youtube and not clip.get("youtube"):
        description = "%s\n\nFull episode: %s\n\n%s#shorts #podcast" % (
            clip["caption"], landing, (AI_LINE + "\n\n") if row["ai_voices"] else "")
        clip["youtube"] = queue_youtube(source, episode_id, clip["headline"], description, payload.channel, True,
                                        "%s-%d" % (episode_id, n))
        done.append("YouTube Shorts")
    if payload.buffer and not clip.get("buffer"):
        try:
            _, found = buffer.channels(fresh=True)
        except Exception:
            found = []
        sent = []
        with closing(buffer.database()) as db, db:
            for channel in found:
                service = channel["service"]
                board, link = "", ""
                if service == "pinterest":
                    board = buffer.choose_board(channel, "")
                    if not board:
                        continue
                    link = landing
                    text = (clip["caption"] + "\n\nListen to the full episode of " + details["title"] + ".")[:buffer.PIN_TEXT]
                elif service == "tiktok":
                    text = (clip["headline"] + "\n\n" + clip["caption"] + "\n\nFull episode: keepitrealnow.com (link in bio)"
                            + "\n\n#podcast #health #parenting")[:buffer.TIKTOK_TEXT]
                else:
                    text = buffer.x_text(clip["headline"] + " 🎧", "", landing)
                db.execute("""INSERT OR IGNORE INTO posts(source,identifier,channel,service,due,state,title,text,video_path,board,url)
                              VALUES('podcast',?,?,?,?,'scheduled',?,?,?,?,?)""",
                           ("%s-%d" % (episode_id, n), channel["id"], service, time.time(),
                            clip["headline"][:buffer.PIN_TITLE], text, str(source), board, link))
                sent.append(buffer.SERVICES[service])
        if sent:
            buffer.start()
            clip["buffer"] = sent
            done.extend(sent)
    if not done:
        raise HTTPException(409, "Nothing new to post: this clip already went out, or no channel is connected.")
    update(episode_id, clips=json.dumps(clips))
    return overview()


# ---------------------------------------------------------------- public: feed, Listen page, sound, cover

def published_rows():
    with closing(database()) as db:
        return db.execute("SELECT * FROM episodes WHERE published!='' AND status='ready' ORDER BY n DESC").fetchall(), show(db)


@router.get("/podcast/cover.jpg")
def cover():
    return FileResponse(cover_path(), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=3600"})


@router.get("/podcast/audio/{episode_id}.mp3")
def public_audio(episode_id: str):
    with closing(database()) as db:
        row = find(db, episode_id)
    path = root() / episode_id / "episode.mp3"
    if not row["published"] or not path.exists():
        raise HTTPException(404, "That episode is not out yet.")
    return FileResponse(path, media_type="audio/mpeg", headers={"Cache-Control": "public, max-age=86400"})


def x(value):
    return html.escape(str(value or ""), quote=True)


@router.get("/podcast/feed.xml")
def feed():
    rows, details = published_rows()
    category = details["category"]
    parent, child = APPLE_SUB.get(category, (category, ""))
    category_xml = ('<itunes:category text="%s"><itunes:category text="%s"/></itunes:category>' % (x(parent), x(child))
                    if child else '<itunes:category text="%s"/>' % x(parent))
    items = []
    for row in rows:
        notes = full_description(row, details, row["website"])
        items.append(
            "<item><title>%s</title><description>%s</description><itunes:summary>%s</itunes:summary>"
            '<guid isPermaLink="false">trafficlift-podcast-%s</guid><pubDate>%s</pubDate>'
            '<enclosure url="%s/podcast/audio/%s.mp3" length="%d" type="audio/mpeg"/>'
            "<itunes:duration>%d</itunes:duration><itunes:episode>%d</itunes:episode>"
            "<itunes:episodeType>full</itunes:episodeType><itunes:explicit>false</itunes:explicit>"
            "<link>%s</link></item>" % (
                x(row["title"]), x(notes), x(notes), row["id"], x(row["published"]), site(), row["id"],
                row["bytes"], int(row["seconds"]), row["n"], x(row["website"] or site() + "/podcast")))
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" '
        'xmlns:atom="http://www.w3.org/2005/Atom"><channel>'
        '<atom:link href="%s/podcast/feed.xml" rel="self" type="application/rss+xml"/>'
        "<title>%s</title><link>%s/podcast</link><language>en-us</language>"
        "<description>%s</description><itunes:summary>%s</itunes:summary><itunes:author>%s</itunes:author>"
        "<itunes:owner><itunes:name>%s</itunes:name><itunes:email>%s</itunes:email></itunes:owner>"
        '<itunes:image href="%s/podcast/cover.jpg?v=%s"/><image><url>%s/podcast/cover.jpg?v=%s</url>'
        "<title>%s</title><link>%s/podcast</link></image>%s"
        "<itunes:explicit>false</itunes:explicit><itunes:type>episodic</itunes:type>"
        "<copyright>%s %s</copyright>%s</channel></rss>" % (
            site(), x(details["title"]), site(), x(details["description"]), x(details["description"]),
            x(details["author"]), x(details["author"]), x(details["email"]), site(), x(details["cover"]),
            site(), x(details["cover"]), x(details["title"]), site(), category_xml,
            datetime.date.today().year, x(details["author"]), "".join(items)))
    return Response(body, media_type="application/rss+xml; charset=utf-8", headers={"Cache-Control": "public, max-age=600"})


@router.get("/podcast")
def listen():
    """The public Listen page: every episode with a play button, and the ways to follow."""
    rows, details = published_rows()
    follow = ['<a href="/podcast/feed.xml">Podcast feed (RSS)</a>']
    if details["spotify"]:
        follow.insert(0, '<a href="%s">Spotify</a>' % x(details["spotify"]))
    if details["apple"]:
        follow.insert(0, '<a href="%s">Apple Podcasts</a>' % x(details["apple"]))
    episodes = "".join(
        '<article><h2>%s</h2><p class="muted">Episode %d · %s · %s</p>'
        '<audio controls preload="none" src="/podcast/audio/%s.mp3"></audio>%s%s</article>' % (
            x(row["title"]), row["n"], x(row["published"][5:16]), minutes(row["seconds"]), row["id"],
            "".join("<p>%s</p>" % x(part) for part in row["description"].split("\n") if part.strip()),
            '<p class="muted"><em>%s</em></p>' % x(AI_LINE) if row["ai_voices"] else "")
        for row in rows) or '<p class="muted">The first episode is on its way.</p>'
    page_html = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>%s</title><meta name="description" content="%s">
<link rel="alternate" type="application/rss+xml" title="%s" href="/podcast/feed.xml"><base target="_top">
<style>*{box-sizing:border-box}body{margin:0;background:#f6f4ec;color:#1c302c;font:18px/1.6 system-ui,sans-serif}
main{max-width:760px;margin:auto;padding:24px}header{display:flex;gap:22px;align-items:center;flex-wrap:wrap}
header img{width:200px;height:200px;border-radius:16px;box-shadow:0 6px 24px #0003}h1{font:40px/1.15 Georgia,serif;margin:0 0 8px}
h2{font:26px/1.25 Georgia,serif;margin:6px 0}article{background:#fff;border:1px solid #cfd8d0;border-radius:14px;padding:20px;margin:18px 0}
audio{width:100%%;margin:8px 0}.muted{color:#566a63;font-size:15px}a{color:#14513f;font-weight:600}.follow a{margin-right:14px}</style>
<main><header><img src="/podcast/cover.jpg?v=%s" alt="%s cover"><div><h1>%s</h1><p class="muted">with %s</p>
<p class="follow">Follow: %s</p></div></header><p>%s</p>%s
<p class="muted">From <a href="%s">Keep It Real Now</a> · <a href="%s">Get the free email updates</a></p></main></html>""" % (
        x(details["title"]), x(details["description"][:155]), x(details["title"]), x(details["cover"]),
        x(details["title"]), x(details["title"]), x(details["author"]), " ".join(follow), x(details["description"]),
        episodes, SITE, SIGNUP)
    return HTMLResponse(page_html, headers={"Cache-Control": "public, max-age=300"})
