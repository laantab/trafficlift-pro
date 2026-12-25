"""
trafficlift_pro.py
TrafficLift Pro — Autonomous Traffic & Growth Engine  v2.0

FastAPI backend orchestrator:
  GET  /api/v1/health              → service health + AI mode status
 POST  /api/v1/traffic/generate     → scrape + generate + persist campaign
 GET   /api/v1/campaigns/history    → list saved campaigns (paginated)
 GET   /api/v1/campaigns/<id>       → retrieve a single campaign
DELETE /api/v1/campaigns/<id>       → delete a campaign
DELETE /api/v1/campaigns/clear     → clear all history

Run:
  python trafficlift_pro.py
  # or: uvicorn trafficlift_pro:app --host 0.0.0.0 --port 8000 --reload

Environment variables (optional):
  OPENAI_API_KEY    — GPT-4o for AI content generation
  OPENAI_MODEL      — model name (default: gpt-4o)
  MINIMAX_API_KEY   — MiniMax API key for video/avatar generation
  MINIMAX_GROUP_ID  — MiniMax Group ID
  HOST              — bind host (default: 0.0.0.0)
  PORT              — bind port (default: 8000)
  LOG_LEVEL         — DEBUG | INFO | WARNING (default: INFO)
"""

from __future__ import annotations

import os
import sys
import logging
import traceback
from datetime import datetime, timezone
from typing import Annotated, Optional

from dotenv import load_dotenv

# Load .env (if present) BEFORE importing anything that reads os.getenv.
# On Render / production, env vars come from the platform and .env is absent
# — load_dotenv() is a no-op in that case, so this is safe everywhere.
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'), encoding='utf-8-sig')
from backend.research_config import load_research_config, research_status
load_research_config()

from fastapi import Depends, FastAPI, HTTPException, status, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator

# ── Local imports ────────────────────────────────────────────────────────────
# Ensure the project root is on sys.path so `from backend.X import Y` works
# even when launched via `uvicorn trafficlift_pro:app` from a different cwd.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backend.scrape import ProductScraper, ScrapedProduct
from backend.db import CampaignDB
from backend.generate import (
    TrafficLiftGenerator,
    CompiledPackage,
    PinterestSEOEngine,
    ShortFormVideoBlueprint,
    YouTubeShortsBlueprint,
    TwitterViralThread,
    PaidAdPackage,
    AdCopyVariations,
)
from backend.video import (
    MiniMaxVideoClient,
    MiniMaxVideoError,
    build_trafficlift_short_prompt,
)
from backend.product_scout import router as product_scout_router

# ── Logging ─────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("trafficlift_pro")

# ── App config ──────────────────────────────────────────────────────────────

APP_NAME = "TrafficLift Pro"
APP_VERSION = "3.0.10"
DESCRIPTION = (
    "Autonomous AI traffic engine for online entrepreneurs. "
    "Paste a product URL — get Pinterest SEO, TikTok scripts, YouTube Shorts, "
    "Twitter/X Threads, and paid ad copy in seconds. "
    "Powered by OpenAI GPT-4o and MiniMax with SQLite campaign history."
)

app = FastAPI(
    title=APP_NAME,
    description=DESCRIPTION,
    version=APP_VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
    contact={"name": APP_NAME, "url": "https://github.com/trafficlift/pro"},
)

from backend.owner_access import LOCAL_ORIGIN_REGEX, allowed_origins, require_owner

app.add_middleware(
    CORSMiddleware,
    # Only this app's own addresses may call it from a browser.
    allow_origins=allowed_origins(),
    allow_origin_regex=LOCAL_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Singleton services ──────────────────────────────────────────────────────

scraper = ProductScraper()
generator = TrafficLiftGenerator()
db = CampaignDB()

# ─────────────────────────────────────────────────────────────────────────────
# Pydantic Models
# ─────────────────────────────────────────────────────────────────────────────

class GenerateRequest(BaseModel):
    """Payload for the generate endpoint.

    Two input modes are supported:
    • **Scrape mode** — pass ``input_url`` only; backend fetches + extracts.
    • **Safe mode** — pass ``product_payload`` (the winner dict from
      ``/api/v1/find-winner``); backend uses it directly and skips scraping,
      eliminating the anti-bot "Untitled Product" cascade on search URLs.

    At least one of ``input_url`` or ``product_payload`` must be provided.
    When ``product_payload`` is present it wins (no scrape happens).
    """

    input_url: Annotated[str, Field(
        default="",
        description="Product or landing page URL (optional when product_payload is provided).",
        max_length=2000,
    )]
    product_payload: Annotated[Optional[dict], Field(
        default=None,
        description=(
            "Pre-built product dict (e.g. from /api/v1/find-winner). When present, "
            "the backend skips the scrape step and synthesizes a ScrapedProduct "
            "from this data — safer for Amazon search URLs and the 1-click flow."
        ),
    )]
    mode: Annotated[str, Field(
        description="Traffic strategy: 'organic' ($0) or 'paid' (ad scaling).",
        pattern="^(organic|paid)$",
    )]
    target_channels: Annotated[list[str], Field(
        description="Channels to generate assets for.",
        min_length=1,
    )]
    daily_budget: Annotated[float, Field(
        ge=5.0,
        le=10000.0,
        default=25.0,
    )]

    @field_validator("input_url")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        v = (v or "").strip()
        if v and not v.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return v

    @field_validator("product_payload")
    @classmethod
    def _validate_payload(cls, v: Optional[dict]) -> Optional[dict]:
        if v is None:
            return v
        if not isinstance(v, dict):
            raise ValueError("product_payload must be an object")
        # Accept either 'name' or 'title' as the canonical title.
        title = (v.get("name") or v.get("title") or "").strip()
        if not title:
            raise ValueError(
                "product_payload must include at least 'name' (or 'title')."
            )
        v["name"] = title  # canonicalize
        return v

    @field_validator("target_channels")
    @classmethod
    def _validate_channels(cls, v: list[str]) -> list[str]:
        valid = {
            # organic
            "pinterest", "tiktok_organic", "youtube_shorts", "twitter_threads",
            # paid
            "meta_ads", "tiktok_ads",
        }
        invalid = [ch for ch in v if ch not in valid]
        if invalid:
            raise ValueError(f"Unknown channels: {invalid}. Valid: {sorted(valid)}")
        return v

    @model_validator(mode="after")
    def _ensure_one_source(self) -> "GenerateRequest":
        if not (self.input_url or self.product_payload):
            raise ValueError(
                "Provide either input_url or product_payload."
            )
        allowed = {
            "organic": {"pinterest", "tiktok_organic", "youtube_shorts", "twitter_threads"},
            "paid": {"meta_ads", "tiktok_ads"},
        }[self.mode]
        invalid = sorted(set(self.target_channels) - allowed)
        if invalid:
            raise ValueError(
                f"Channels {invalid} do not belong to {self.mode} Growth Strategy mode."
            )
        if len(self.target_channels) != len(set(self.target_channels)):
            raise ValueError("Duplicate target channels are not allowed.")
        return self


class MiniMaxVideoParamsRequest(BaseModel):
    """Request MiniMax video generation parameters."""
    input_url: Annotated[str, Field(min_length=7, max_length=2000)]
    platform: Annotated[str, Field(
        description="Target platform: 'tiktok' | 'youtube' | 'instagram' | 'meta'",
        default="tiktok",
    )]

    @field_validator("input_url")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return v


# ── Video rendering models (actual MiniMax t2v, not just params) ────────────

class VideoSubmitRequest(BaseModel):
    """Payload for POST /api/v1/video/generate (async submit + poll)."""
    prompt: Annotated[str, Field(
        description="Full video prompt (1-7000 chars). Drives both visuals and native audio on H3/H3-Max.",
        min_length=1, max_length=7000,
    )]
    model: Annotated[str, Field(default="MiniMax-H3")] = "MiniMax-H3"
    duration: Annotated[int, Field(ge=4, le=15)] = 15
    ratio: Annotated[str, Field(default="9:16")] = "9:16"
    resolution: Annotated[str, Field(default="768P")] = "768P"
    reference_image_url: Annotated[Optional[str], Field(default=None)] = None


class VideoRenderRequest(VideoSubmitRequest):
    """Payload for POST /api/v1/video/render (submit + block until done)."""
    poll_timeout: Annotated[int, Field(ge=30, le=3600, default=2400)] = 2400


# ─────────────────────────────────────────────────────────────────────────────
# Response Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _pinterest_to_dict(p: PinterestSEOEngine) -> dict:
    """Canonical + aliased Pinterest payload.

    Canonical keys (what the backend serializer emits):
        board_title, pin_title, optimized_description, recommended_keywords,
        suggested_board_names, optimal_pin_dimensions, pin_cta_suggestion

    Aliases (for forward compatibility with consumers that read shorter names):
        pin_description  → optimized_description
        keywords         → recommended_keywords
        suggested_boards → suggested_board_names
        dimensions       → optimal_pin_dimensions
    """
    return {
        # canonical
        "board_title": p.board_title,
        "pin_title": p.pin_title,
        "optimized_description": p.optimized_description,
        "recommended_keywords": p.recommended_keywords,
        "suggested_board_names": p.suggested_board_names,
        "optimal_pin_dimensions": p.optimal_pin_dimensions,
        "pin_cta_suggestion": p.pin_cta_suggestion,
        # aliases (preferred by current frontend)
        "pin_description": p.optimized_description,
        "keywords": p.recommended_keywords,
        "suggested_boards": p.suggested_board_names,
        "dimensions": p.optimal_pin_dimensions,
    }

def _tiktok_to_dict(v: ShortFormVideoBlueprint) -> dict:
    return {
        "hook_0_3s": v.hook_0_3s,
        "problem_3_10s": v.problem_3_10s,
        "solution_10_25s": v.solution_10_25s,
        "call_to_action": v.call_to_action,
        "suggested_hashtags": v.suggested_hashtags,
        "estimated_duration": v.estimated_duration,
        "hook_type": v.hook_type,
    }

def _youtube_to_dict(y: YouTubeShortsBlueprint) -> dict:
    return {
        "video_title": y.video_title,
        "title_tags": y.title_tags,
        "hook_segment": y.hook_segment,
        "body_segment": y.body_segment,
        "call_to_action": y.call_to_action,
        "description_template": y.description_template,
        "suggested_thumbnails": y.suggested_thumbnails,
        "estimated_duration": y.estimated_duration,
        "shorts_hashtags": y.shorts_hashtags,
        "seo_tips": y.seo_tips,
    }

def _twitter_to_dict(t: TwitterViralThread) -> dict:
    return {
        "thread_theme": t.thread_theme,
        "tweets": t.tweets,
        "suggested_hashtags": t.suggested_hashtags,
        "cta_final_tweet": t.cta_final_tweet,
        "optimal_posting_time": t.optimal_posting_time,
    }

def _ad_copy_to_dict(ac: AdCopyVariations) -> dict:
    return {
        "headline": ac.headline_v1,
        "headline_v2": ac.headline_v2,
        "primary_text": ac.primary_text,
        "description": ac.description,
        "cta_label": ac.cta_label,
    }

def _paid_to_dict(p: PaidAdPackage) -> dict:
    return {
        "allocated_daily_budget": p.allocated_daily_budget,
        "ad_copy": {k: _ad_copy_to_dict(v) for k, v in p.ad_copy.items()},
        "audience_suggestions": p.audience_suggestions,
        "platform_recommendations": p.platform_recommendations,
        "creative_specs": p.creative_specs,
    }

def _compile_package_response(pkg: CompiledPackage, mode: str) -> dict:
    compiled = {}

    if pkg.pinterest_seo_engine:
        compiled["pinterest_seo_engine"] = _pinterest_to_dict(pkg.pinterest_seo_engine)

    if pkg.short_form_video_blueprint:
        compiled["short_form_video_blueprint"] = _tiktok_to_dict(pkg.short_form_video_blueprint)

    if pkg.youtube_shorts_blueprint:
        compiled["youtube_shorts_blueprint"] = _youtube_to_dict(pkg.youtube_shorts_blueprint)

    if pkg.twitter_viral_thread:
        compiled["twitter_viral_thread"] = _twitter_to_dict(pkg.twitter_viral_thread)

    if pkg.paid_ad_package:
        compiled = _paid_to_dict(pkg.paid_ad_package)   # paid mode: flat structure

    return compiled

def _get_ai_mode() -> str:
    """Highest-priority AI mode available."""
    if generator._has_openai:
        return "openai"
    if generator._minimax:
        return "minimax"
    return "template_fallback"


def _payload_to_scraped_product(payload: dict, fallback_url: str = "") -> ScrapedProduct:
    """Synthesize a ScrapedProduct from a /find-winner winner dict.

    This is the "safe path" that bypasses the URL scraper — eliminates the
    anti-bot "Untitled Product" cascade on Amazon search URLs. Any field
    that's missing from the payload falls back to safe defaults so the
    downstream generator never receives a blank string for a required field.
    """
    name = (payload.get("name") or payload.get("title") or "Untitled Product").strip()
    description = (
        payload.get("angle")
        or payload.get("pin_description")
        or payload.get("description")
        or ""
    ).strip()
    url = (
        payload.get("url")
        or fallback_url
        or ""
    ).strip()
    image = (
        payload.get("image_url")
        or payload.get("primary_image")
        or ""
    ).strip()
    category = (payload.get("category") or "").strip()
    keywords = payload.get("hashtags") or payload.get("raw_keywords") or []
    if isinstance(keywords, str):
        keywords = [k.strip() for k in keywords.split() if k.strip()]

    # raw_text gives the AI generator something to riff on when scraping was skipped.
    raw_text_parts = [name, description, category, " ".join(keywords or [])]
    raw_text = " \n".join(p for p in raw_text_parts if p)

    return ScrapedProduct(
        url=url or "https://example.com/",
        title=name,
        description=description or name,
        primary_image=image or None,
        additional_images=[],
        price=None,
        site_name=category or None,
        raw_keywords=list(keywords or []),
        raw_text=raw_text,
    )


# ─────────────────────────────────────────────────────────────────────────────
# API Routes
# ─────────────────────────────────────────────────────────────────────────────

@app.on_event("startup")
def stage_hosted_video_assets():
    """Only prepare prerequisites; does not enable hosted video creation."""
    if os.getenv("TRAFFICLIFT_HOSTED_VIDEO_PREPARE") == "1":
        import threading
        from backend.hosted_video_bootstrap import provision
        threading.Thread(target=provision, name="hosted-video-preparation", daemon=True).start()


@app.get("/api/v1/video-readiness", include_in_schema=False)
def hosted_video_readiness():
    """Read-only deployment readiness, without exposing local paths or secrets."""
    import json
    from pathlib import Path
    from fastapi.responses import JSONResponse
    if os.getenv("TRAFFICLIFT_HOSTED_VIDEO_PREPARE") != "1":
        return {"state": "disabled", "customer_rendering_enabled": False}
    status_file = Path(os.getenv("TRAFFICLIFT_HOSTED_MODEL_DIR", "/var/data/models")) / "provision-status.json"
    try:
        status = json.loads(status_file.read_text())
        state = status.get("state", "unknown")
    except (OSError, ValueError):
        state = "preparing"
    if state not in ("preparing", "ready", "failed"):
        state = "unknown"
    return {"state": state, "customer_rendering_enabled": os.getenv("TRAFFICLIFT_HOSTED_VIDEO") == "1"}


@app.get("/api/v1/health")
async def health_check():
    """Service health + AI backend status."""
    ai_modes = generator.ai_modes
    return JSONResponse({
        "status": "healthy",
        "service": APP_NAME,
        "version": APP_VERSION,
        "ai_backend_active": _get_ai_mode(),
        "research_connection": research_status(),
        "ai_backends": {
            "openai":  ai_modes["openai"],
            "minimax": ai_modes["minimax"],
        },
        "video_rendering": {
            "configured": MiniMaxVideoClient.is_configured(),
            "models":     MiniMaxVideoClient.supported_models(),
        },
        "campaigns_stored": db.count(),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })


@app.post("/api/v1/traffic/generate", response_model=None)
async def generate_traffic(request: GenerateRequest) -> JSONResponse:
    """
    Full pipeline: input → generate assets → persist → return.

    Two input modes are supported (decided by the request body):

    1. **Scrape mode** — only ``input_url`` is provided. The URL is fetched
       and parsed; anti-bot failures surface as HTTP 503.
    2. **Safe mode** — ``product_payload`` is provided (e.g. the winner dict
       from ``/api/v1/find-winner``). The URL is never fetched, so Amazon
       search URLs and other anti-bot targets cannot break the pipeline.
       ``input_url`` is optional in this mode and only used for record-keeping.

    Organic channels: pinterest, tiktok_organic, youtube_shorts, twitter_threads
    Paid channels:    meta_ads, tiktok_ads
    """
    log.info("Request: mode=%s channels=%s url=%s payload=%s",
             request.mode, request.target_channels,
             request.input_url, bool(request.product_payload))

    start_ts = datetime.now(timezone.utc)

    # ── Resolve the ScrapedProduct (scrape vs. safe payload) ──────────────
    product: ScrapedProduct
    source_kind = "scrape"

    if request.product_payload:
        # ── SAFE PATH ──────────────────────────────────────────────────────
        # Build the ScrapedProduct directly from the winner dict. No network.
        try:
            product = _payload_to_scraped_product(
                request.product_payload,
                fallback_url=request.input_url,
            )
        except Exception as exc:
            log.error("Payload normalization failed: %s\n%s", exc, traceback.format_exc())
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"product_payload could not be normalized: {exc}",
            )
        source_kind = "payload"
    else:
        # ── SCRAPE PATH ────────────────────────────────────────────────────
        try:
            product = scraper.scrape(request.input_url)
        except Exception as exc:
            log.error("Scrape failed: %s\n%s", exc, traceback.format_exc())
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Could not reach URL. Verify it is publicly accessible: {request.input_url}",
            )

    # ── Generate ──────────────────────────────────────────────────────────
    try:
        pkg: CompiledPackage = generator.generate(
            product=product,
            mode=request.mode,
            target_channels=request.target_channels,
            daily_budget=request.daily_budget,
        )
        elapsed_ms = (datetime.now(timezone.utc) - start_ts).total_seconds() * 1000
    except Exception as exc:
        log.error("Generation failed: %s\n%s", exc, traceback.format_exc())
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Content generation failed: {exc}",
        )

    # ── Build compiled response ────────────────────────────────────────────
    compiled = _compile_package_response(pkg, request.mode)
    ai_mode = _get_ai_mode()

    # ── Persist to SQLite ──────────────────────────────────────────────────
    try:
        record = db.save(
            input_url=request.input_url or product.url,
            mode=request.mode,
            channels=request.target_channels,
            budget=request.daily_budget,
            product_title=product.title,
            product_image=product.primary_image,
            assets={**compiled, '_product_source': {'scraped_product': product.to_dict(),
                    'video_facts': {key: request.product_payload.get(key) for key in
                        ('seller_benefit','seller_benefit_source','seller_facts','research_sources','evidence_origin')
                        if request.product_payload and request.product_payload.get(key)},
                    **({'video_facts': {'research_sources': [{'title': product.title, 'url': product.url,
                         'snippet': product.description}]}} if source_kind == 'scrape' and product.description else {})}},
            ai_mode=ai_mode,
        )
        campaign_id = record.id
    except Exception as exc:
        log.warning("DB save failed (non-fatal): %s", exc)
        campaign_id = None

    return JSONResponse({
        "success": True,
        "campaign_id": campaign_id,
        "input_url": request.input_url or product.url,
        "source": source_kind,
        "mode": request.mode,
        "scraped_product": product.to_dict(),
        "compiled_package": compiled,
        "meta": {
            "ai_mode": ai_mode,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "processing_time_ms": round(elapsed_ms),
        },
    })


# ── MiniMax video params endpoint ──────────────────────────────────────────

@app.post("/api/v1/minimax/video-params")
async def minimax_video_params(request: MiniMaxVideoParamsRequest) -> JSONResponse:
    """
    Generate MiniMax-compatible video generation parameters for a product URL.
    Returns seed prompt, aspect ratio, and style hints ready to paste into
    MiniMax Hailuo AI or any compatible t2v pipeline.

    Requires MINIMAX_API_KEY and MINIMAX_GROUP_ID in environment.
    """
    try:
        product: ScrapedProduct = scraper.scrape(request.input_url)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Could not scrape URL: {exc}",
        )

    result = generator.minimax_video_params(product, request.platform)
    return JSONResponse({
        "success": True,
        "input_url": request.input_url,
        "platform": request.platform,
        "product_title": product.title,
        **result,
    })


# ── MiniMax actual video rendering endpoints ──────────────────────────────
# These call MiniMax t2v (H3 / H3-Max / Hailuo-2.3) and return a real MP4 URL,
# unlike /minimax/video-params which only returns seed parameters.

def _video_client() -> MiniMaxVideoClient:
    """Build a fresh MiniMaxVideoClient (cheap to construct)."""
    if not MiniMaxVideoClient.is_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "MINIMAX_API_KEY is not configured on this deployment. "
                "Add it in the Render dashboard (Environment → Environment Variables) "
                "to enable video rendering."
            ),
        )
    return MiniMaxVideoClient()


@app.get("/api/v1/video/models")
async def list_video_models() -> JSONResponse:
    """List supported MiniMax video models and their constraints."""
    return JSONResponse({
        "configured": MiniMaxVideoClient.is_configured(),
        "models": [
            {
                "id":                model_id,
                "supports_native_audio": model_id in ("MiniMax-H3", "MiniMax-H3-Max"),
                "duration_seconds":  [spec["min_dur"], spec["max_dur"]],
                "ratios":            spec["ratios"],
                "resolutions":       spec["resolutions"],
            }
            for model_id, spec in MiniMaxVideoClient.SUPPORTED_MODELS.items()
        ],
    })


@app.post("/api/v1/video/generate", dependencies=[Depends(require_owner)])
async def submit_video(request: VideoSubmitRequest) -> JSONResponse:
    """
    Submit an async video generation task. Returns immediately with a
    `task_id`. Frontend should poll `/api/v1/video/status/{task_id}` until
    `status == 'succeeded'` to obtain `video_url`.
    """
    client = _video_client()
    try:
        task = client.submit(
            prompt=request.prompt,
            model=request.model,
            duration=request.duration,
            ratio=request.ratio,
            resolution=request.resolution,
            reference_image_url=request.reference_image_url,
        )
    except MiniMaxVideoError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return JSONResponse({"success": True, "task": task.to_dict()})


@app.get("/api/v1/video/status/{task_id}", dependencies=[Depends(require_owner)])
async def video_status(
    task_id: str,
    model: Annotated[str, Query(description="MiniMax model used to submit the task")] = "MiniMax-H3",
) -> JSONResponse:
    """Poll a previously submitted video task for current status + video_url."""
    client = _video_client()
    try:
        task = client.query(task_id, model=model)
    except MiniMaxVideoError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return JSONResponse({"success": True, "task": task.to_dict()})


@app.post("/api/v1/video/render", dependencies=[Depends(require_owner)])
async def render_video(request: VideoRenderRequest) -> JSONResponse:
    """
    Submit a video task AND block until it reaches a terminal status, then
    return the final `video_url`. Suitable for synchronous frontends where
    the user is waiting on a single result.

    Note: H3 typically takes 15-30 minutes. Use the async `/video/generate`
    endpoint for a better UX, or call this with `poll_timeout >= 1800`.
    """
    client = _video_client()
    try:
        task = client.render(
            prompt=request.prompt,
            model=request.model,
            duration=request.duration,
            ratio=request.ratio,
            resolution=request.resolution,
            reference_image_url=request.reference_image_url,
            poll_timeout=request.poll_timeout,
        )
    except MiniMaxVideoError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))
    return JSONResponse({"success": True, "task": task.to_dict()})


# ── Campaign history endpoints ─────────────────────────────────────────────

@app.get("/api/v1/campaigns/history", dependencies=[Depends(require_owner)])
async def list_campaigns(
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JSONResponse:
    """
    Retrieve saved campaigns, newest first.

    Returns a lightweight summary (id, url, mode, title, image, timestamp)
    for the history list in the frontend.
    """
    records = db.list_history(limit=limit, offset=offset)
    return JSONResponse({
        "campaigns": [
            {
                "id": r["id"],
                "input_url": r["input_url"],
                "mode": r["mode"],
                "channels": r["channels"],
                "product_title": r["product_title"],
                "product_image": r["product_image"],
                "ai_mode": r["ai_mode"],
                "created_at": r["created_at"],
            }
            for r in records
        ],
        "total": db.count(),
        "limit": limit,
        "offset": offset,
    })


@app.get("/api/v1/campaigns/{campaign_id}", dependencies=[Depends(require_owner)])
async def get_campaign(campaign_id: str) -> JSONResponse:
    """
    Retrieve a single full campaign (including all generated assets).
    Use this to reload a past campaign into the dashboard without re-scraping.
    """
    record = db.get_by_id(campaign_id)
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Campaign not found: {campaign_id}",
        )
    # Rename 'assets' → 'compiled_package' for frontend compatibility
    record["compiled_package"] = record.pop("assets")
    # History must share the live response shape expected by the dashboard.
    record['campaign_id'] = record['id']
    source_packet = record['compiled_package'].pop('_product_source', {})
    record['video_facts'] = source_packet.get('video_facts', {})
    record['scraped_product'] = source_packet.get('scraped_product') or {
        'title': record.get('product_title') or record.get('input_url', ''),
        'primary_image': record.get('product_image'),
        'description': '',
    }
    record['meta'] = {'ai_mode': record.get('ai_mode', 'saved'), 'processing_time_ms': 0,
                      'restored_from_history': True}
    return JSONResponse(record)


@app.delete("/api/v1/campaigns/{campaign_id}", dependencies=[Depends(require_owner)])
async def delete_campaign(campaign_id: str) -> JSONResponse:
    """Delete a specific campaign by ID."""
    deleted = db.delete(campaign_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Campaign not found: {campaign_id}",
        )
    return JSONResponse({"success": True, "deleted": campaign_id})


class BatchDeleteCampaignsRequest(BaseModel):
    campaign_ids: list[str] = Field(min_length=1, max_length=200)


@app.post("/api/v1/campaigns/delete-selected", dependencies=[Depends(require_owner)])
async def delete_selected_campaigns(request: BatchDeleteCampaignsRequest) -> JSONResponse:
    """Delete only checked cleanup candidates; all other campaigns are retained."""
    ids = request.campaign_ids
    if len(ids) != len(set(ids)):
        raise HTTPException(status_code=422, detail="Duplicate campaign IDs are not allowed.")
    if not all(len(i) == 36 and i.count("-") == 4 for i in ids):
        raise HTTPException(status_code=422, detail="Invalid campaign ID.")
    deleted = db.delete_many(ids)
    return JSONResponse({"success": True, "deleted": deleted, "requested": len(ids)})


@app.delete("/api/v1/campaigns/clear", dependencies=[Depends(require_owner)])
async def clear_all_campaigns() -> JSONResponse:
    """Delete ALL saved campaigns. Use with caution."""
    count = db.clear_all()
    return JSONResponse({
        "success": True,
        "deleted": count,
        "message": f"Cleared {count} campaign(s)",
    })


# ── Root ───────────────────────────────────────────────────────────────────

# Mount the product-scout router (trending/evergreen product suggestions).
app.include_router(product_scout_router)
from backend.photo_video_api import router as photo_video_router
app.include_router(photo_video_router)
from backend.campaign_api import router as campaign_router
app.include_router(campaign_router)
from backend.pinterest_queue import router as pinterest_queue_router
app.include_router(pinterest_queue_router)
from backend.autopilot import router as autopilot_router
app.include_router(autopilot_router)
from backend.ad_results import router as results_router
app.include_router(results_router)
from backend.video_editor_in_chief import router as video_editor_in_chief_router
app.include_router(video_editor_in_chief_router)
from backend.production_scene_editor import router as production_scene_editor_router
app.include_router(production_scene_editor_router)
# Isolated, disabled-by-default paid HeyGen video provider.
from backend.heygen_video_api import router as heygen_video_router
app.include_router(heygen_video_router)

from backend.krea_video_api import router as krea_video_router
app.include_router(krea_video_router)
# One generation, three free local social aspect-ratio exports.
from backend.social_exports_api import router as social_exports_router
app.include_router(social_exports_router)
from backend.publishing_api import router as publishing_router
app.include_router(publishing_router)
from backend.tiktok_drafts import router as tiktok_draft_router
app.include_router(tiktok_draft_router)
# Separate disabled-by-default low-cost Wan visual trial.
from backend.wan_video_api import router as wan_video_router
app.include_router(wan_video_router)
# Owner-only, no-provider-spend assembly of existing presenter footage.
from backend.premium_ad_api import router as premium_ad_router
app.include_router(premium_ad_router)
from backend.pin_image_api import router as pin_image_router
app.include_router(pin_image_router)
# Owner-only 30-day TikTok growth planner. Free local rendering; never posts.
from backend.growth_api import router as growth_router
app.include_router(growth_router)
from backend.growth_youtube import router as growth_youtube_router
app.include_router(growth_youtube_router)
# Scoreboard: reads results, chooses the next tip video, asks the owner about larger changes.
from backend.scoreboard import router as scoreboard_router
app.include_router(scoreboard_router)
# Blog Writer: the plan of blog posts for keepitrealnow.com, drafts to read, one button to publish.
from backend.blog_writer import router as blog_writer_router
app.include_router(blog_writer_router)
from backend.pilot_budget import router as pilot_budget_router
app.include_router(pilot_budget_router)
from backend.blog_assistant import router as blog_assistant_router
app.include_router(blog_assistant_router)
from backend.auto_blog import router as auto_blog_router
app.include_router(auto_blog_router)
from backend.comment_replies import router as comment_replies_router
app.include_router(comment_replies_router)
# PDF Ideas: problems people are asking about, a saved shortlist, and a PDF guide made from one.
from backend.pdf_ideas import router as pdf_ideas_router
app.include_router(pdf_ideas_router)
from backend.auto_guide import router as auto_guide_router
app.include_router(auto_guide_router)

from backend.product_results import router as product_results_router
app.include_router(product_results_router)
# Hands a finished video to the Pinterest tab the owner has open.
from backend.pin_relay import router as pin_relay_router
app.include_router(pin_relay_router)
from backend.growth_facebook import router as growth_facebook_router
app.include_router(growth_facebook_router)
from backend.facebook_publisher import router as facebook_publisher_router
app.include_router(facebook_publisher_router)
from backend.instagram_publisher import router as instagram_publisher_router
app.include_router(instagram_publisher_router)
from backend.buffer_publisher import router as buffer_publisher_router
app.include_router(buffer_publisher_router)
from backend.drive_backup import router as drive_backup_router
app.include_router(drive_backup_router)
from backend.studio_drive import router as studio_drive_router
app.include_router(studio_drive_router)
from backend.pinterest_agent import router as pinterest_agent_router
app.include_router(pinterest_agent_router)
from backend.trending import router as trending_router
app.include_router(trending_router)
from backend.podcast import router as podcast_router
app.include_router(podcast_router)
from backend.growth_instagram import router as growth_instagram_router
app.include_router(growth_instagram_router)
# One-use free-trial links for the birthday newspaper (the page itself has no server).
from backend.newspaper_trials import router as newspaper_trials_router
app.include_router(newspaper_trials_router)
# Plain-text daily report fetched by the owner's scheduled email (private key in the address).
from backend.daily_report import router as daily_report_router
app.include_router(daily_report_router)
from backend.text_out import router as text_out_router
app.include_router(text_out_router)


@app.get("/manifest.webmanifest", include_in_schema=False)
async def mobile_manifest():
    """Same-origin install metadata; no service-worker or desktop UI changes."""
    from fastapi.responses import FileResponse
    from pathlib import Path
    root = Path(__file__).resolve().parent
    return FileResponse(root / "manifest.webmanifest", media_type="application/manifest+json",
                        headers={"Cache-Control": "public, max-age=3600"})


@app.get("/mobile-icon.png", include_in_schema=False)
async def mobile_icon():
    """Recovered Factory brand artwork, specifically cropped for small screens."""
    from fastapi.responses import FileResponse
    from pathlib import Path
    root = Path(__file__).resolve().parent
    return FileResponse(root / "static" / "icons" / "factory-mobile-192.png", media_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/mobile-icon-512.png", include_in_schema=False)
async def mobile_icon_large():
    """Render a crisp larger shortcut icon from the approved bundled artwork."""
    from io import BytesIO
    from pathlib import Path
    from fastapi.responses import Response
    from PIL import Image
    root = Path(__file__).resolve().parent
    with Image.open(root / "static" / "icons" / "factory-mobile-192.png") as source:
        large = source.convert("RGBA").resize((512, 512), Image.Resampling.LANCZOS)
        output = BytesIO()
        large.save(output, format="PNG", optimize=True)
    return Response(output.getvalue(), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/", include_in_schema=False)
async def root():
    """Open the customer dashboard; keep developer API docs at /docs."""
    from fastapi.responses import FileResponse
    from pathlib import Path
    return FileResponse(Path(__file__).resolve().with_name("index.html"), media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get('/launch-studio', include_in_schema=False)
def launch_studio():
    from fastapi.responses import FileResponse
    from pathlib import Path
    return FileResponse(Path(__file__).resolve().parent / 'static' / 'launch-studio.html',
                        media_type='text/html', headers={'Cache-Control': 'no-store',
                        'Referrer-Policy': 'no-referrer',
                        'Content-Security-Policy': "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; media-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})


# ─────────────────────────────────────────────────────────────────────────────
# Entry Point
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn

    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8000"))
    reload = os.getenv("RELOAD", "true").lower() in ("true", "1", "yes")

    log.info("Starting %s v%s on http://%s:%d", APP_NAME, APP_VERSION, host, port)

    if not generator._has_openai:
        log.warning("OPENAI_API_KEY not set — running in template fallback mode")

    if not generator._minimax:
        log.info("MINIMAX_API_KEY not set — MiniMax video params unavailable")

    uvicorn.run(
        "trafficlift_pro:app",
        host=host,
        port=port,
        reload=reload,
        log_level=os.getenv("LOG_LEVEL", "info").lower(),
    )

