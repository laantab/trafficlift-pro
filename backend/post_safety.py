"""Shared, durable exact-media send claims. No provider calls or automatic retries."""
import hashlib
import sqlite3
import time
from contextlib import contextmanager, closing
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from backend.photo_video_api import storage, video_guard

router = APIRouter(prefix='/api/v1/post-safety')


class DuplicatePost(RuntimeError):
    pass


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


@contextmanager
def database():
    root = storage() / 'post-safety'
    root.mkdir(parents=True, exist_ok=True)
    marker = root / 'required'
    ledger = root / 'claims.sqlite3'
    if marker.exists() and not ledger.exists():
        raise DuplicatePost('Posting ledger is missing. Restore it before sending anything.')
    with closing(sqlite3.connect(ledger, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE IF NOT EXISTS claims (platform TEXT, account TEXT, media TEXT, '
                   'operation TEXT, state TEXT, updated REAL, PRIMARY KEY(platform,account,media))')
        db.execute('BEGIN IMMEDIATE')
        yield db
    marker.touch(exist_ok=True)


def send(platform, account, path, operation, action, history=()):
    """Claim before external side effects; even an ambiguous result consumes the claim.

    Legacy non-scheduled rows are conservatively seeded for this destination.
    Historical queues did not store account IDs, so a reconnect may cause a safe
    false positive. Never infer that missing historical media was not posted.
    """
    if not account:
        raise DuplicatePost('Posting account is unknown; nothing new was sent.')
    media = digest(path)
    historical = []
    if platform == 'pinterest':
        history = list(history) + pinterest_history(operation)
    for old_path, old_operation in history:
        if Path(old_path).is_file():
            historical.append((digest(old_path), old_operation))
    with database() as db:
        for old_media, old_operation in historical:
            db.execute('INSERT OR IGNORE INTO claims VALUES(?,?,?,?,?,?)',
                       (platform, str(account), old_media, old_operation, 'legacy_hold', time.time()))
        inserted = db.execute('INSERT OR IGNORE INTO claims VALUES(?,?,?,?,?,?)',
                              (platform, str(account), media, operation, 'unconfirmed', time.time())).rowcount
        if not inserted:
            raise DuplicatePost('This exact media was already sent or its prior outcome is uncertain. '
                                'Reconcile the existing post before any retry; no new send was made.')
    # No expiring lease: losing a response must never authorize a second send.
    result = action()
    with database() as db:
        db.execute('UPDATE claims SET state=?,updated=? WHERE platform=? AND account=? AND media=?',
                   ('submitted', time.time(), platform, str(account), media))
    return result


def pinterest_history(operation):
    """Bridge old direct/Buffer history without decrypting credentials or making requests."""
    root = storage() / 'campaigns'
    found = []
    for name, query in (
        ('pinterest.sqlite', "SELECT campaign FROM pins WHERE state NOT IN ('scheduled','uploading')"),
        ('buffer.sqlite', "SELECT source,identifier,video_path FROM posts WHERE service='pinterest' "
                          "AND state NOT IN ('scheduled','sending')")):
        path = root / name
        if not path.exists():
            continue
        with closing(sqlite3.connect(path, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            for row in db.execute(query):
                if name == 'pinterest.sqlite':
                    old_operation = 'pinterest:' + row['campaign']
                    media = root / row['campaign'] / 'video.mp4'
                else:
                    old_operation = 'buffer:' + row['source'] + ':' + row['identifier']
                    media = row['video_path']
                if old_operation != operation:
                    found.append((media, old_operation))
    return found


@router.get('')
def status(request: Request):
    video_guard(request)
    with database() as db:
        rows = [dict(r) for r in db.execute('SELECT platform,account,operation,state,updated '
                                           'FROM claims ORDER BY updated DESC LIMIT 100')]
    return JSONResponse({'claims': rows, 'scope': 'Exact file bytes per destination; submitted is not verified public. '
                         'YouTube retains its existing resumable upload and channel deduplication.'},
                        headers={'Cache-Control': 'private, no-store'})
