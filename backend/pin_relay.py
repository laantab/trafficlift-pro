"""The page that hands one finished video to the Pinterest "Create Pin" tab that opened it.

Pinterest only takes a video as a file chosen in its own page, and its page may
not read from other websites. So the Pinterest tab opens this page, this page
reads the video as the signed-in owner, and passes it back to that tab only.
The page itself holds nothing private; the video it reads stays owner-only.
"""
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

router = APIRouter()


@router.get("/pin-relay", include_in_schema=False)
def page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "pin-relay.html",
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})
