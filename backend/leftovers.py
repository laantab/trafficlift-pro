"""Clear the half-made pieces of videos that failed, so they do not fill the site's storage.

A finished video removes its own working pieces. One that stops partway leaves them behind for good.
Only named working files are removed, and only from a video that failed, or a tip video that did not pass
its checks (nobody can open those). Finished videos, campaigns held for review, the owner's own photos and
every record are left alone.
"""
import logging
import shutil
import sqlite3
from contextlib import closing

log = logging.getLogger(__name__)
PIECES = ("part[0-9]*.mp4", "overlay[0-9]*.png", "stock[0-9]*.mp4", "stock[0-9]*.jpg", "scene[0-9]*.jpg",
          "video.mp4", "audio-headroom.mp4", "voice.wav", "closing.wav", "parts", "frames")


def clear_folder(folder):
    """Remove one failed video's working pieces. Returns the bytes freed."""
    freed = 0
    if not folder.is_dir() or folder.is_symlink():
        return freed
    for pattern in PIECES:
        for piece in folder.glob(pattern):
            try:
                if piece.is_file() and not piece.is_symlink():
                    size = piece.stat().st_size
                    piece.unlink()
                    freed += size
            except OSError:
                log.warning("A leftover piece could not be removed")
    return freed


def free_mb():
    from backend import photo_video_api as studio
    return shutil.disk_usage(studio.storage()).free // (1024 * 1024)


def sweep():
    """Clear every failed tip video and campaign video. Never raises, and never runs during a render."""
    from backend import campaign_api, growth_api
    from backend.campaign_api import render_lock
    if not render_lock.acquire(False):
        return 0
    freed = 0
    try:
        for module, table, states in ((growth_api, "videos", "'failed','held'"), (campaign_api, "jobs", "'failed'")):
            try:
                with closing(module.database()) as db:
                    failed = [row[0] for row in db.execute("SELECT id FROM %s WHERE status IN (%s)" % (table, states))]
                freed += sum(clear_folder(module.root() / job) for job in failed
                             if len(job) == 32 and job.isalnum())
            except (sqlite3.Error, OSError):
                log.exception("Leftover video pieces could not be checked")
        if freed:
            log.warning("LEFTOVERS cleared %d MB; %d MB free", freed // (1024 * 1024), free_mb())
    except Exception:
        log.exception("Leftover video pieces could not be cleared")
    finally:
        render_lock.release()
    return freed
