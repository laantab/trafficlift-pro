import base64
from contextlib import closing
import io
import json
import logging
import shutil
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Literal
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field, HttpUrl
from backend import photo_video_api as studio
from backend.campaign_editor import EditorialHold, verified
from backend.campaigns import ASSETS, HOLIDAY, plan, render_campaign

router = APIRouter()
render_lock = threading.Lock()
log = logging.getLogger(__name__)


def root():
    folder = studio.storage() / "campaigns"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def database():
    db = sqlite3.connect(root() / "campaigns.sqlite")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS products (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, product TEXT, variant INTEGER, status TEXT)")
    return db


class Product(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    destination: HttpUrl
    feature: str = Field(min_length=3, max_length=120)
    prompt: str = Field(default="", max_length=100)
    affiliate: bool = False
    # One extra line for the post text, such as a new-customer offer and its link. Shown just above the product link.
    offer: str = Field(default="", max_length=160, pattern=r"^[^\r\n]*$")
    interior_pdf: str = Field(default="", max_length=50_000_000)
    images: list[str] = Field(min_length=1, max_length=3)


class Story(BaseModel):
    hook: str = Field(min_length=4, max_length=100)
    situation: str = Field(min_length=4, max_length=140)
    takeaway: str = Field(min_length=4, max_length=160)
    invitation: str = Field(min_length=4, max_length=90)


class Campaign(BaseModel):
    story: Story | None = None
    product: str = Field(max_length=40)
    request_id: uuid.UUID


@router.get("/owner")
@router.get("/campaigns")
def page():
    return FileResponse(ASSETS.parents[1] / "static" / "campaigns.html")


@router.get("/api/v1/campaign-products")
def products(request: Request):
    studio.video_guard(request)
    with database() as db:
        return [{"id":"holiday", "name":HOLIDAY["name"]}] + [
            {"id":row["id"], "name":json.loads(row["data"])["name"], "real_photo":bool(json.loads(row["data"]).get("real_photo"))} for row in db.execute("SELECT * FROM products")]


class StoreLink(BaseModel):
    destination: HttpUrl
    affiliate: bool = False


@router.post("/api/v1/campaign-products/{key}/link")
def change_store_link(key: str, link: StoreLink, request: Request):
    """Point a saved product at a new store page (for example, an Amazon link with the owner's Associates tag).
    Only posts made after the change use it."""
    studio.video_guard(request)
    if request.headers.get("origin", "").rstrip("/") != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "Change the link from TrafficLift.")
    with database() as db:
        row = db.execute("SELECT data FROM products WHERE id=?", (key,)).fetchone()
        if not row:
            raise HTTPException(404, "Choose a saved product first.")
        data = json.loads(row["data"])
        data["destination"] = str(link.destination)
        data["affiliate"] = link.affiliate
        db.execute("UPDATE products SET data=? WHERE id=?", (json.dumps(data), key))
    return {"id": key, "name": data["name"], "destination": data["destination"], "affiliate": data["affiliate"]}


@router.post("/api/v1/campaign-products")
def save_product(product: Product, request: Request):
    from PIL import Image, ImageOps
    studio.video_guard(request)
    key = uuid.uuid4().hex
    folder = root() / key
    folder.mkdir()
    try:
        data = product.model_dump(mode="json", exclude={"images","interior_pdf"})
        for i, encoded in enumerate(product.images):
            if len(encoded) > 3_000_000:
                raise ValueError("The product image is too large.")
            with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True))) as im:
                if im.width * im.height > 12_000_000:
                    raise ValueError("Please resize the image before saving.")
                pic = ImageOps.exif_transpose(im).convert("RGB")
                pic.thumbnail((1400,1600))
                pic.save(folder / f"{i}.jpg", quality=88)
        if product.interior_pdf:
            import pypdfium2 as pdfium
            from pypdfium2 import raw
            try:
                with pdfium.PdfDocument(base64.b64decode(product.interior_pdf,validate=True)) as pdf:
                    if not 2 <= len(pdf) <= 600:
                        raise ValueError("Use an interior with 2 to 600 pages.")
                    selected = min(1, len(pdf)-2)
                    for index in range(min(len(pdf)-1, 40)):
                        with closing(pdf[index]) as page:
                            if any(page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE])):
                                selected = index
                                break
                    for slot, index in enumerate((selected,selected+1), start=1):
                        with closing(pdf[index]) as page:
                            scale = min(2, 1400/max(page.get_size()))
                            bitmap = page.render(scale=scale)
                            bitmap.to_pil().convert("RGB").save(folder/f"{slot}.jpg",quality=88)
                            bitmap.close()
            except Exception as exc:
                raise ValueError("The interior PDF could not be read.") from exc
        with database() as db:
            db.execute("INSERT INTO products VALUES (?,?)",(key,json.dumps(data)))
    except (ValueError, OSError) as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(422,"Check the cover image and optional interior PDF. Use an unlocked PDF with 2 to 600 pages.") from exc
    return {"id":key}


class RealPhoto(BaseModel):
    image: str = Field(min_length=1, max_length=3_000_000)
    source: str = Field(min_length=3, max_length=500)
    permission: Literal["owned", "licensed"]
    approved: Literal[True]


@router.post("/api/v1/campaign-products/{key}/real-photo")
def save_real_photo(key: str, photo: RealPhoto, request: Request):
    """Attach a source-cleared lifestyle hook to an existing product; never replace its artwork."""
    from PIL import Image, ImageOps
    studio.video_guard(request)
    if request.headers.get("origin", "").rstrip("/") != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "Save the photo from TrafficLift.")
    with closing(database()) as db, db:
        if not db.execute("SELECT 1 FROM products WHERE id=?", (key,)).fetchone():
            raise HTTPException(404, "Choose a saved product first.")
        source = photo.source.strip()
        if len(source) < 3:
            raise HTTPException(422, "Record where the photo came from and permission to use it.")
        filename = uuid.uuid4().hex + ".jpg"
        folder = root() / key / "real-photo"
        try:
            with Image.open(io.BytesIO(base64.b64decode(photo.image, validate=True))) as im:
                if im.width * im.height > 12_000_000:
                    raise ValueError("Please resize the photo.")
                pic = ImageOps.exif_transpose(im).convert("RGB")
                pic.thumbnail((1400, 1600))
                folder.mkdir(exist_ok=True)
                pic.save(folder / filename, quality=88)
        except (ValueError, OSError, Image.DecompressionBombError) as exc:
            raise HTTPException(422, "Use a valid, resized photo.") from exc
        # Immutable asset names prevent replacing art while a rendering job reads it.
        db.execute("BEGIN IMMEDIATE")
        data = json.loads(db.execute("SELECT data FROM products WHERE id=?", (key,)).fetchone()["data"])
        data["real_photo"] = {"filename": filename, "source": source,
                              "permission": photo.permission, "approved": True}
        db.execute("UPDATE products SET data=? WHERE id=?", (json.dumps(data), key))
    return {"id": key, "real_photo": True}


def approved_photo(key, product):
    record = product.get("real_photo")
    if not record:
        return None
    try:
        name = record["filename"]
        if (uuid.UUID(hex=Path(name).stem).hex + ".jpg" != name
                or record["approved"] is not True
                or record["permission"] not in ("owned", "licensed")
                or len(record["source"].strip()) < 3):
            raise ValueError("Missing approval or source")
        path = root() / key / "real-photo" / name
        if not path.is_file():
            raise ValueError("Missing photo")
        return path
    except (KeyError, TypeError, AttributeError, ValueError):
        raise HTTPException(409, "The approved real photo is missing or invalid. Save an approved photo before making this ad.")


def build(job, product, images, lines, holiday=False):
    try:
        from backend.campaigns import own_hooks
        if not holiday and not product.get("story") and not product.get("next_up") and not own_hooks(product):
            from backend import hook_check, viral_hooks
            # The built-in opening is checked before the video is made. A stronger written one replaces it.
            written = viral_hooks.write(product, earlier_hooks(job))
            if written and written["score"] >= hook_check.hook_score(lines[0]):
                lines = [written["hook"], *lines[1:]]
                product = {**product, "cover_text": written["cover"]}
                if written["title"]:
                    product["title_text"] = written["title"]
        render_campaign(root()/job, product, images, lines)
        remember_title(job, product["name"])
        status = "ready"
    except EditorialHold:
        log.exception("Campaign held by editorial review")
        status = "held"
    except Exception:
        log.exception("Campaign render failed")
        status = "failed"
    finally:
        try:
            with database() as db:
                db.execute("UPDATE jobs SET status=? WHERE id=?",(status,job))
        finally:
            render_lock.release()


def remember_title(job, name):
    """Keep which product a video's title belongs to, so the Analytics page can match a title without the name."""
    try:
        title = json.loads((root()/job/"shorts.json").read_text(encoding="utf-8"))["title"]
        with database() as db:
            db.execute("CREATE TABLE IF NOT EXISTS titles (title TEXT PRIMARY KEY, product TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO titles VALUES (?,?)", (title.strip().casefold(), name))
    except Exception:
        log.exception("Could not note the video's title")


def titled_product(title):
    """The product name a video title was made for, or None."""
    try:
        with database() as db:
            db.execute("CREATE TABLE IF NOT EXISTS titles (title TEXT PRIMARY KEY, product TEXT NOT NULL)")
            row = db.execute("SELECT product FROM titles WHERE title=?", (str(title or "").strip().casefold(),)).fetchone()
        return row[0] if row else None
    except Exception:
        return None


def spoken_next_up(key):
    """Next-up openings this product has already used. Kept after old videos are cleared, so each runs once."""
    try:
        with closing(database()) as db:
            db.execute("CREATE TABLE IF NOT EXISTS next_up_used (product TEXT NOT NULL, hook TEXT NOT NULL)")
            return [r[0] for r in db.execute("SELECT hook FROM next_up_used WHERE product=?", (key,))]
    except Exception:
        log.exception("Could not read the next-up openings already used")
        return []


def remember_next_up(key, hook):
    try:
        with closing(database()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS next_up_used (product TEXT NOT NULL, hook TEXT NOT NULL)")
            db.execute("INSERT INTO next_up_used VALUES (?,?)", (key, hook))
    except Exception:
        log.exception("Could not note a next-up opening")


def earlier_hooks(job):
    """Spoken openings already used for this job's product."""
    with closing(database()) as db:
        row = db.execute("SELECT product FROM jobs WHERE id=?", (job,)).fetchone()
        others = [r[0] for r in db.execute("SELECT id FROM jobs WHERE product=? AND id!=?", (row[0], job))] if row else []
    hooks = []
    for other in others:
        try:
            hooks.append(json.loads((root()/other/"shorts.json").read_text(encoding="utf-8"))["hook"])
        except (OSError, ValueError, KeyError):
            continue
    return hooks


def picture_order(images, earlier):
    """The pictures for a video, in an order no earlier video of the same opening used.

    Videos made before this rule used the pictures as given, so that order is never used again."""
    given = [str(i) for i in images]
    orders, seen = [], {tuple(given)}
    for flip in (False, True):
        base = list(images[::-1]) if flip else list(images)
        for shift in range(len(base)):
            order = base[shift:] + base[:shift]
            key = tuple(str(i) for i in order)
            if key not in seen:
                seen.add(key)
                orders.append(order)
    return orders[earlier % len(orders)] if orders else list(images)


def counted(product, channel, opening=None):
    """The product with its counted link in place of the store page, so clicks from the post are counted.
    A video gets the link for its own opening, so the advertising agent can tell which opening sells."""
    from backend import product_results
    try:
        if opening is not None and channel == "video":
            return dict(product, destination=product_results.opening_link(
                str(product["destination"]), product["name"], opening, bool(product.get("affiliate"))))
        return product_results.with_counted(product, channel)
    except Exception:
        log.exception("Counted link unavailable; posting the store page itself")
        return product


def advertised(job, saved):
    """The product a finished video is about: the saved product, or the special edition the video was made for.

    Every network asks here, so the title, words and link of a post always match its video."""
    try:
        edition = json.loads((root()/job/"edition.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return saved
    return {**saved, **edition}


def launch(key, job, rotate=False, story=None):
    """Start one campaign render. Autopilot passes rotate to reuse the oldest opening."""
    from backend.campaigns import PRODUCT_HOOKS
    with database() as db:
        prior = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        if prior:
            if prior["product"] != key or (prior["variant"] == -1) != bool(story):
                raise HTTPException(409,"This request belongs to another product.")
            return {"id":job}
        holiday = key == "holiday"
        if holiday:
            product = HOLIDAY
            images = [ASSETS/(s+".jpg") for s in ["prompt","prompt","art","cover"]]
        else:
            saved = db.execute("SELECT data FROM products WHERE id=?", (key,)).fetchone()
            if not saved:
                raise HTTPException(404,"Choose a saved product.")
            product = json.loads(saved["data"])
            photos = sorted((root()/key).glob("*.jpg"))
            if not photos:
                raise HTTPException(409, "Save actual product artwork before making this ad.")
            images = [photos[0], photos[min(1,len(photos)-1)], photos[-1], photos[0]]
        # Validate the configured asset before reserving a render or consuming an opening.
        hook_photo = approved_photo(key, product) if not holiday and not story else None
        if not render_lock.acquire(False):
            raise HTTPException(409,"Another campaign is rendering. Try again when it finishes.")
        folder = root()/job
        try:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] >= 100:
                raise HTTPException(409,"Campaign storage is full.")
            used = [r[0] for r in db.execute("SELECT variant FROM jobs WHERE product=? AND status IN ('ready','rendering') ORDER BY rowid",(key,))]
            openings = 3 if holiday else len(PRODUCT_HOOKS)
            # Newer openings run first; the original three come last.
            order = list(range(3, openings)) + list(range(min(3, openings)))
            variant = next((i for i in order if i not in used), None)
            if not story:
                from backend import ad_agent
                chosen = ad_agent.choose_opening(key, used, order, openings, rotate)
                if chosen is not None:
                    variant = chosen
            if story:
                variant = -1
                product = {**product, "story": True, "cover_text": "What would you say?"}
                lines = [story.hook, story.situation, story.takeaway, f"{story.invitation} {product['name']}."]
                if product["affiliate"]:
                    lines[1] += " I earn a commission through my link."
            if variant is None and rotate:
                # Every opening has run: repeat the one used longest ago.
                variant = min(range(openings), key=lambda i: max(n for n, v in enumerate(used) if v == i))
            if variant is None:
                raise HTTPException(409,"Every campaign opening has been used for this product.")
            studio.reserve_hosted_render()
            folder.mkdir()
            db.execute("INSERT INTO jobs VALUES (?,?,?,?)",(job,key,variant,"rendering"))
            db.commit()
            if not story:
                lines = plan(product, variant, holiday)
                if not holiday:
                    from backend.campaigns import with_next_up
                    product, lines = with_next_up(product, lines, earlier_hooks(job) + spoken_next_up(key))
                    if product.get("next_up"):
                        remember_next_up(key, lines[0])
            edition = product.pop("edition", None)
            if edition is not None:
                # The couples edition: its own pictures and its own counted link. The birthday openings' results stay clean.
                from backend.campaigns import DAY_WE_MET_EDITION, DAY_WE_MET_PICTURES
                # The same person/photo must come before the personalized newspaper reveal.
                # Rotating the four visual roles would break the before/after story.
                images = list(DAY_WE_MET_PICTURES)
                product = {**product, "photo_first": "couples"}
                (folder/"edition.json").write_text(json.dumps(DAY_WE_MET_EDITION), encoding="utf-8")
            product = counted(product, "video", None if story else variant if edition is None else edition)
            if not story and edition is None:
                from backend import ad_agent
                # A repeated opening shows the pictures in a new order, so the video is new and
                # YouTube does not refuse it as a copy of one already posted.
                if hook_photo is not None:
                    images = [hook_photo, photos[0], photos[-1], photos[0]]
                    product = {**product, "photo_first": "approved"}
                else:
                    images = picture_order(images, ad_agent.times_run(key, variant))
                ad_agent.record_launch(job, key, variant)
            threading.Thread(target=build,args=(job,product,images,lines,holiday),daemon=True).start()
        except Exception:
            render_lock.release()
            raise
    return {"id":job}


@router.post("/api/v1/ad-campaigns")
def create(payload: Campaign, request: Request):
    studio.video_guard(request)
    return launch(payload.product, payload.request_id.hex, story=payload.story)


@router.on_event("startup")
def recover_interrupted_jobs():
    if (studio.storage()/"campaigns"/"campaigns.sqlite").exists():
        with database() as db:
            db.execute("UPDATE jobs SET status='failed' WHERE status='rendering'")
            for row in db.execute("SELECT id FROM jobs WHERE status='ready'").fetchall():
                if not (root()/row["id"]/"editorial.json").is_file():
                    db.execute("UPDATE jobs SET status='legacy' WHERE id=?", (row["id"],))


@router.get("/api/v1/ad-campaigns/{job}")
def status(job: uuid.UUID, request: Request):
    studio.video_guard(request)
    with database() as db:
        row = db.execute("SELECT status FROM jobs WHERE id=?", (job.hex,)).fetchone()
    if not row:
        raise HTTPException(404,"Campaign was not found.")
    if row[0]=="legacy":
        return {"status":"held"}
    if row[0]=="ready" and not (root()/job.hex/"editorial.json").is_file():
        return {"status":"held"}
    metadata = root()/job.hex/"shorts.json"
    if row[0] == "ready" and metadata.is_file():
        return {"status": "ready", "shorts": json.loads(metadata.read_text(encoding="utf-8"))}
    return {"status":row[0]}


@router.get("/api/v1/ad-campaigns/{job}/{asset}")
def download(job: uuid.UUID, asset: Literal["video","kit"], request: Request):
    if status(job,request)["status"] != "ready":
        raise HTTPException(409,"The campaign is still awaiting a successful render.")
    from backend.drive_offload import drive_link
    if drive_link(root()/job.hex) and not (root()/job.hex/"video.mp4").is_file():
        return RedirectResponse(drive_link(root()/job.hex), status_code=303)
    if not verified(root()/job.hex, asset):
        raise HTTPException(409,"This export needs a fresh editorial review. Create a new campaign.")
    name = "video.mp4" if asset=="video" else "campaign.zip"
    return FileResponse(root()/job.hex/name, media_type="video/mp4" if asset=="video" else "application/zip",
                        filename=None if asset=="video" else "TrafficLift-Campaign.zip",headers={"Cache-Control":"private, no-store"})


@router.get("/tiktokJ5cLFIPmQdLhcgAzOgbqi4NvjLG1hk94.txt", response_class=PlainTextResponse, include_in_schema=False)
def tiktok_site_verification():
    return "tiktok-developers-site-verification=J5cLFIPmQdLhcgAzOgbqi4NvjLG1hk94"


@router.get("/terms", include_in_schema=False)
def public_terms():
    return FileResponse(ASSETS.parents[1] / "static" / "terms.html")


@router.get("/privacy", include_in_schema=False)
def public_privacy():
    return FileResponse(ASSETS.parents[1] / "static" / "privacy.html")
