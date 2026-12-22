"""Text Out: text a product to people the owner knows, from the owner's own phone.

The owner keeps a contact list here, picks a product and the people to tell, and each text
opens in the phone's Messages app ready to send (or goes through the owner's iPhone shortcut,
which sends a small batch from the owner's own number). Nothing is sent from this server:
there is no texting service behind it. The list remembers who already got which product,
so nobody is texted twice about the same thing.
"""
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend import campaign_api, pinterest_queue, product_results

router = APIRouter(tags=["text out"])
owner = [Depends(pinterest_queue.owner)]
WEBSITE = "https://www.keepitrealnow.com"
BATCH = 20  # texts per shortcut run, so the phone company doesn't treat it as spam

# Ready-made words for products whose links are already known. Others get a plain message
# the owner can edit; edits are saved per product.
STARTERS = {
    "the ai economic shift": (
        "Hi {first}! I just published my new book, The AI Economic Shift. It's a practical guide to "
        "protecting your job and your money as AI changes how we work.\n\n"
        "Watch the 8-second video: https://www.youtube.com/shorts/pBnvcV8A46s\n\n"
        "Get it on Amazon: https://www.amazon.com/dp/B0HWZNXDS1\n\n"
        "More from me: " + WEBSITE + "\n\n"
        "I'd really appreciate your support, and please pass it on to anyone it could help!\n- Lonnie"),
}


def starter(name):
    return STARTERS.get(name.strip().lower()) or (
        "Hi {first}! I wanted to share something I made: %s.\n\nTake a look here: {link}\n\n"
        "More from me: %s\n\nI'd really appreciate your support, and please pass it on!\n- Lonnie" % (name, WEBSITE))


def plain_amazon(text):
    """Amazon forbids commission links in text messages, so the Associates tag comes off here (the store page stays)."""
    return re.sub(r"(https?://(?:[\w-]+\.)*amazon\.[\w.]+/[^\s?]*)\?(\S*)", lambda m: m[1] + (
        "" if re.search(r"(?:^|&)tag=", m[2]) else "?" + m[2]), str(text))


def database():
    db = sqlite3.connect(campaign_api.root() / "text_out.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS contacts (phone TEXT PRIMARY KEY, name TEXT NOT NULL, added REAL NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS messages (product TEXT PRIMARY KEY, text TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS sent (product TEXT NOT NULL, phone TEXT NOT NULL, at REAL NOT NULL,
        PRIMARY KEY(product, phone))""")
    # Kept apart from contacts, so adding the same contacts file again never undoes someone's "stop".
    db.execute("CREATE TABLE IF NOT EXISTS stopped (phone TEXT PRIMARY KEY, at REAL NOT NULL)")
    return db


def phone_number(raw):
    """A phone number in +15551234567 form, or None when it can't be a real number."""
    raw = str(raw or "").strip()
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+"):
        return "+" + digits if 8 <= len(digits) <= 15 else None
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits[0] == "1":
        return "+" + digits
    return None


class Person(BaseModel):
    name: str = Field(default="", max_length=300)
    phone: str = Field(default="", max_length=300)


class Import(BaseModel):
    people: list[Person] = Field(max_length=5000)


class Message(BaseModel):
    product: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=1500)


class Sent(BaseModel):
    product: str = Field(min_length=1, max_length=80)
    phones: list[str] = Field(max_length=500)


class Stop(BaseModel):
    phone: str = Field(max_length=40)
    stop: bool


@router.get("/textout", include_in_schema=False)
@router.get("/text-out", include_in_schema=False)
@router.get("/textout/", include_in_schema=False)
@router.get("/TextOut", include_in_schema=False)
def page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "text-out.html",
                        headers={"Cache-Control": "no-store"})


@router.get("/api/v1/text-out", dependencies=owner)
def state():
    """Everything the page needs: products with their words and counted link, contacts, and who got what."""
    with closing(database()) as db:
        saved = {r["product"]: r["text"] for r in db.execute("SELECT product, text FROM messages")}
        contacts = [dict(r) for r in db.execute("SELECT phone, name FROM contacts ORDER BY name COLLATE NOCASE")]
        sent = {}
        for r in db.execute("SELECT product, phone FROM sent"):
            sent.setdefault(r["product"], []).append(r["phone"])
        stopped = [r["phone"] for r in db.execute("SELECT phone FROM stopped")]
    products = []
    for name, store, affiliate in product_results.safe_catalog():
        try:
            link = product_results.counted_link(store, name, "text", affiliate)
        except Exception:
            link = store
        products.append({"name": name, "link": plain_amazon(link),
                         "text": plain_amazon(saved.get(name) or starter(name))})
    return {"products": products, "contacts": contacts, "sent": sent, "stopped": stopped, "batch": BATCH}


@router.post("/api/v1/text-out/contacts", dependencies=owner)
def add_contacts(body: Import):
    """Add people to the list. Numbers already on it, and numbers that can't be real, are skipped."""
    added = duplicate = unusable = 0
    now = time.time()
    with closing(database()) as db, db:
        for person in body.people:
            phone = phone_number(person.phone)
            if not phone:
                unusable += 1
                continue
            name = re.sub(r"\s+", " ", person.name).strip() or phone
            if db.execute("INSERT OR IGNORE INTO contacts VALUES (?,?,?)", (phone, name[:120], now)).rowcount:
                added += 1
            else:
                duplicate += 1
    return {"added": added, "duplicates": duplicate, "unusable": unusable}


@router.delete("/api/v1/text-out/contacts/{phone}", dependencies=owner)
def remove_contact(phone: str):
    with closing(database()) as db, db:
        db.execute("DELETE FROM contacts WHERE phone=?", (phone,))
        db.execute("DELETE FROM sent WHERE phone=?", (phone,))
    return {"ok": True}


@router.put("/api/v1/text-out/message", dependencies=owner)
def save_message(body: Message):
    with closing(database()) as db, db:
        db.execute("INSERT INTO messages VALUES (?,?) ON CONFLICT(product) DO UPDATE SET text=excluded.text",
                   (body.product, body.text))
    return {"ok": True}


@router.post("/api/v1/text-out/sent", dependencies=owner)
def mark_sent(body: Sent):
    now = time.time()
    with closing(database()) as db, db:
        for phone in body.phones:
            if not phone_number(phone):
                raise HTTPException(422, "Not a phone number.")
            db.execute("INSERT OR IGNORE INTO sent VALUES (?,?,?)", (body.product, phone, now))
    return {"ok": True}


@router.delete("/api/v1/text-out/sent", dependencies=owner)
def unmark_sent(body: Sent):
    with closing(database()) as db, db:
        for phone in body.phones:
            db.execute("DELETE FROM sent WHERE product=? AND phone=?", (body.product, phone))
    return {"ok": True}


@router.post("/api/v1/text-out/stop", dependencies=owner)
def stop_texting(body: Stop):
    """Remember that someone asked for no more texts, about any product (or that they changed their mind)."""
    phone = phone_number(body.phone)
    if not phone:
        raise HTTPException(422, "Not a phone number.")
    with closing(database()) as db, db:
        if body.stop:
            db.execute("INSERT OR IGNORE INTO stopped VALUES (?,?)", (phone, time.time()))
        else:
            db.execute("DELETE FROM stopped WHERE phone=?", (phone,))
    return {"ok": True}
