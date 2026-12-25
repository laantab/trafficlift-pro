"""Persistent conservative cost reservations for the approved 60-day PDF pilot.

Reservations are maximum allowances, NOT provider invoices. They are never
refunded automatically, even after errors: an uncertain call may be billable.
This controls the wrapped PDF/research operations, not other account usage.
"""
from contextlib import contextmanager, closing
from datetime import datetime
from zoneinfo import ZoneInfo
import math
import sqlite3
import time
import uuid

from fastapi import APIRouter, HTTPException, Request
from backend import photo_video_api as studio

router = APIRouter(prefix='/api/v1/pilot-budget')
ZONE = ZoneInfo('America/Los_Angeles')
START = datetime(2026, 12, 16, tzinfo=ZONE).timestamp()
END = datetime(2027, 2, 14, tzinfo=ZONE).timestamp()
PERIOD = 30 * 86400
LIMITS = {'writing': 2500, 'research': 1000}  # integer US cents; $15 stays held


def configured():
    directory = studio.storage()
    present = (directory / 'pilot-budget.sqlite3').exists()
    required = (directory / 'pilot-budget-required').exists()
    if required and not present:
        raise HTTPException(503, 'Pilot ledger is missing. Paid work is blocked until it is restored.')
    if not present:
        return False
    with database() as db:
        policy = db.execute('SELECT 1 FROM policy WHERE id=1').fetchone()
    if required and not policy:
        raise HTTPException(503, 'Pilot policy is missing. Paid work is blocked until it is restored.')
    return policy is not None


@contextmanager
def database():
    directory = studio.storage()
    directory.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / 'pilot-budget.sqlite3', timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS policy (id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL)')
        db.execute('''CREATE TABLE IF NOT EXISTS reservations (
            id TEXT PRIMARY KEY, at REAL NOT NULL, period INTEGER NOT NULL,
            category TEXT NOT NULL, cents INTEGER NOT NULL, operation TEXT NOT NULL)''')
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise


def reserve(category, cents, operation, now=None):
    """Claim the ceiling BEFORE a provider call; concurrency/crashes cannot refund it."""
    if category not in LIMITS or type(cents) is not int or cents <= 0:
        raise ValueError('Invalid cost reservation')
    if not configured():
        return None
    now = time.time() if now is None else now
    with database() as db:
        policy = db.execute('SELECT enabled FROM policy WHERE id=1').fetchone()
        if policy is None:
            return None  # Existing manual behavior until owner activates pilot controls.
        if not policy['enabled'] or not START <= now < END:
            raise HTTPException(402, 'Pilot paid work is paused or the 60-day pilot has ended.')
        period = int((now - START) // PERIOD)
        used = db.execute('SELECT COALESCE(SUM(cents),0) FROM reservations WHERE period=? AND category=?',
                          (period, category)).fetchone()[0]
        total = db.execute('SELECT COALESCE(SUM(cents),0) FROM reservations').fetchone()[0]
        monthly = db.execute('SELECT COALESCE(SUM(cents),0) FROM reservations WHERE period=?', (period,)).fetchone()[0]
        if used + cents > LIMITS[category] or monthly + cents > 5000 or total + cents > 10000:
            raise HTTPException(402, 'Pilot allowance reached. No paid request was sent.')
        identifier = uuid.uuid4().hex
        db.execute('INSERT INTO reservations VALUES(?,?,?,?,?,?)',
                   (identifier, now, period, category, cents, operation[:80]))
        return identifier


def ceiling(system, problem, output_tokens):
    """Whole cents that one text call can never exceed: every input byte counted as a token, at the
    highest price GPT-4o has been sold at ($5 in, $15 out, per million tokens)."""
    size = len(system.encode('utf-8')) + len(problem.encode('utf-8')) + 200
    return math.ceil(size * 0.0005 + output_tokens * 0.0015)


def writing(model, problem, output_tokens, operation='pdf-guide', cents=100):
    # A caller may set aside its own exact ceiling() instead of the flat $1.
    # $1 ceilings exceed the verified GPT-4o text price for these bounded inputs.
    # No tools, images, custom base URL or automatic retries are allowed.
    if not configured():
        return None
    if model != 'gpt-4o' or not isinstance(problem, str) or len(problem.encode('utf-8')) > 16000 or not 1 <= output_tokens <= 4000:
        raise HTTPException(402, 'This model or request has no verified pilot cost bound. No paid request was sent.')
    import os
    if os.getenv('OPENAI_BASE_URL'):
        raise HTTPException(402, 'Custom AI endpoints are not covered by the pilot allowance.')
    return reserve('writing', cents, operation)


def research(operation='basic-search'):
    # Basic Tavily search <= $0.008/credit at verification; reserve $0.02 per attempt,
    # even when free credits may apply. Never use this allowance for advanced tools.
    return reserve('research', 2, operation)


def snapshot():
    configured()  # Missing activated ledgers must not be recreated as empty budgets.
    with database() as db:
        policy = db.execute('SELECT enabled FROM policy WHERE id=1').fetchone()
        records = [dict(r) for r in db.execute('SELECT * FROM reservations ORDER BY at')]
    current = int((time.time() - START) // PERIOD) if START <= time.time() < END else None
    current_records = [r for r in records if r['period'] == current]
    return {'configured': policy is not None, 'enabled': bool(policy and policy['enabled'] and current is not None),
            'start': '2026-12-16', 'end_exclusive': '2027-02-14', 'period_days': 30,
            'currency': 'USD', 'period_ceiling_cents': 5000, 'total_ceiling_cents': 10000,
            'category_ceiling_cents': LIMITS, 'held_reserve_cents': 1500,
            'reserved_ceiling_cents': sum(r['cents'] for r in records), 'reservations': records,
            'current_period': current,
            'period_reserved_cents': sum(r['cents'] for r in current_records),
            'actual_provider_charges': None,
            'scope': 'Wrapped PDF and researched-blog writing, PDF/blog research, and product/TikTok trend Tavily searches only. Other providers, hosting and pre-existing agents are excluded.',
            'automatic_content_pipeline': False}


def owner(request, mutate=False):
    studio.video_guard(request)
    if mutate and request.headers.get('origin', '').rstrip('/') != str(request.base_url).rstrip('/'):
        raise HTTPException(403, 'Open the official TrafficLift website.')


@router.get('')
def status(request: Request):
    owner(request)
    from fastapi.responses import JSONResponse
    return JSONResponse(snapshot(), headers={'Cache-Control': 'private, no-store'})


@router.post('/activate')
def activate(request: Request):
    owner(request, True)
    if not START <= time.time() < END:
        raise HTTPException(409, 'Outside the approved pilot dates.')
    directory = studio.storage()
    if (directory / 'pilot-budget-required').exists():
        configured()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'pilot-budget-required').write_text('Organic Lift: preserve the ledger; do not reset.\n', encoding='utf-8')
    with database() as db:
        db.execute('INSERT INTO policy VALUES(1,1) ON CONFLICT(id) DO UPDATE SET enabled=1')
    return snapshot()


@router.post('/pause')
def pause(request: Request):
    owner(request, True)
    directory = studio.storage()
    if (directory / 'pilot-budget-required').exists():
        configured()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'pilot-budget-required').write_text('Organic Lift: preserve the ledger; do not reset.\n', encoding='utf-8')
    with database() as db:
        db.execute('INSERT INTO policy VALUES(1,0) ON CONFLICT(id) DO UPDATE SET enabled=0')
    return snapshot()
