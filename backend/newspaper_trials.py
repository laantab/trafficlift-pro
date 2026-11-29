"""One-use free-trial links for the birthday newspaper.

The newspaper is a static page with no server of its own, so it asks this app
whether a trial code is still unused. A code unlocks one clean copy for the
first device that redeems it; a forwarded link finds the code already used.
"""
import json
import secrets
import sqlite3
import time
from contextlib import closing

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend import campaign_api, pinterest_queue

router = APIRouter(prefix="/api/v1/newspaper-trials", tags=["newspaper trials"])
SITE = "https://laantab.github.io"
PAGE = SITE + "/day-I-was-born-newspaper/"
# The same device may redeem again for a short while, so a cancelled print
# dialog or a paper jam does not waste the tester's one copy.
GRACE_SECONDS = 30 * 60
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
CODE_LENGTH = 12


def database():
    db = sqlite3.connect(campaign_api.root() / "newspaper_trials.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS trials(
        code TEXT PRIMARY KEY, label TEXT DEFAULT '', created REAL, used REAL, device TEXT DEFAULT '')""")
    return db


class Batch(BaseModel):
    count: int = Field(default=10, ge=1, le=50)
    label: str = Field(default="", max_length=60)


def rows():
    with closing(database()) as db:
        found = [dict(r) for r in db.execute("SELECT code,label,created,used FROM trials ORDER BY created DESC, rowid DESC")]
    for row in found:
        row["link"] = PAGE + "?trial=" + row["code"]
    return found


@router.get("", dependencies=[Depends(pinterest_queue.owner)])
def listing():
    return rows()


@router.post("", dependencies=[Depends(pinterest_queue.owner)])
def create(batch: Batch):
    now = time.time()
    with closing(database()) as db, db:
        for _ in range(batch.count):
            code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
            db.execute("INSERT INTO trials(code,label,created) VALUES(?,?,?)", (code, batch.label.strip(), now))
    return rows()


def redeem_code(code, device, now=None):
    """Use a trial code once. Returns "ok", "used" or "unknown"."""
    now = now or time.time()
    with closing(database()) as db, db:
        first = db.execute("UPDATE trials SET used=?, device=? WHERE code=? AND used IS NULL", (now, device, code))
        if first.rowcount:
            return "ok"
        row = db.execute("SELECT used,device FROM trials WHERE code=?", (code,)).fetchone()
    if not row:
        return "unknown"
    if device and row["device"] == device and now - row["used"] < GRACE_SECONDS:
        return "ok"
    return "used"


def answer(data):
    # Only the newspaper page may read this answer from a browser.
    return JSONResponse(data, headers={"Access-Control-Allow-Origin": SITE, "Vary": "Origin", "Cache-Control": "no-store"})


@router.post("/redeem")
async def redeem(request: Request):
    """Called by the newspaper page. Sent as plain text so the browser needs no preflight."""
    raw = await request.body()
    try:
        data = json.loads(raw[:400])
        code, device = str(data["code"]).strip().lower()[:CODE_LENGTH], str(data.get("device", ""))[:64]
    except (ValueError, KeyError, TypeError):
        return answer({"ok": False, "reason": "unknown"})
    if len(code) != CODE_LENGTH or any(c not in ALPHABET for c in code):
        return answer({"ok": False, "reason": "unknown"})
    result = redeem_code(code, device)
    return answer({"ok": result == "ok", "reason": result})
