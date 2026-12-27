"""Google Gemini pictures and voiceovers, used only when GEMINI_API_KEY is set.

Two helpers, both of which return None on any problem (no key, free-tier limit, network error, odd reply)
so the existing free tools keep working:

* background(prompt)  -> JPEG bytes of a scene with NO product in it. The product's own photo is always
  pasted on top by the caller, so a pin never shows an AI-made copy of the product.
* speech(lines)       -> (list of float32 arrays, 24000) — one clip per line, in one Gemini voice.
  All or nothing: if any line fails, None, and the caller uses the Kokoro voice for every line.

Set GEMINI_MEDIA=off to switch both off without removing the key. Model names can be changed with
GEMINI_IMAGE_MODEL, GEMINI_TTS_MODEL and GEMINI_TEXT_MODEL (comma-separated: the first that answers is used).
Google shuts old models down (gemini-2.5-flash-preview-tts went on Nov 17 2026), so each list ends on a
spare and every refusal is logged with the model's name.
"""
from __future__ import annotations

import base64
import logging
import os
from io import BytesIO

log = logging.getLogger(__name__)
API = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
RATE = 24000
TTS_MODELS = "gemini-3.8-flash-tts,gemini-3.8-flash-lite-tts"
TEXT_MODELS = "gemini-3.8-flash,gemini-3.5-flash-lite"


def models(variable: str, default: str) -> list[str]:
    return [name.strip() for name in os.getenv(variable, default).split(",") if name.strip()]


def text(prompt: str, timeout: float = 60, json_reply: bool = True) -> str | None:
    """Gemini's written answer, from the first text model that answers. None when off or every model fails."""
    if not key():
        return None
    import httpx
    body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.5}}
    if json_reply:
        body["generationConfig"]["responseMimeType"] = "application/json"
    for model in models("GEMINI_TEXT_MODEL", TEXT_MODELS):
        try:
            reply = httpx.post(API % model, json=body, timeout=timeout,
                               headers={"x-goog-api-key": key(), "Content-Type": "application/json"})
            if reply.status_code != 200:
                log.warning("Gemini %s answered %s: %s", model, reply.status_code, reply.text[:200])
                continue
            parts = reply.json()["candidates"][0]["content"]["parts"]
            return "".join(part.get("text", "") for part in parts if not part.get("thought"))
        except Exception:
            log.exception("Gemini %s text failed", model)
    return None


def key() -> str:
    if os.getenv("GEMINI_MEDIA", "").strip().lower() in {"off", "0", "false", "no"}:
        return ""
    return os.getenv("GEMINI_API_KEY", "").strip()


def _ask(model: str, body: dict, timeout: float):
    import httpx
    reply = httpx.post(API % model, json=body, timeout=timeout,
                       headers={"x-goog-api-key": key(), "Content-Type": "application/json"})
    if reply.status_code != 200:
        log.warning("Gemini %s answered %s: %s", model, reply.status_code, reply.text[:200])
        return None
    for candidate in reply.json().get("candidates") or []:
        for part in (candidate.get("content") or {}).get("parts") or []:
            data = part.get("inlineData") or part.get("inline_data")
            if data and data.get("data"):
                return base64.b64decode(data["data"]), data.get("mimeType") or data.get("mime_type") or ""
    log.warning("Gemini %s sent no picture or sound", model)
    return None


def background(prompt: str, size=(1000, 1500)) -> bytes | None:
    """A product-free background scene, cropped to size. None when Gemini is off or fails."""
    if not key():
        return None
    model = os.getenv("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")
    text = (prompt + ". Soft, bright, inviting lifestyle photograph used as a background. Leave the middle "
            "of the picture calm and uncluttered. No people's faces, no products, no packaging, no text, "
            "no letters, no logos, no watermarks.")
    try:
        found = _ask(model, {"contents": [{"parts": [{"text": text}]}],
                             "generationConfig": {"responseModalities": ["IMAGE"],
                                                  "imageConfig": {"aspectRatio": "2:3"}}}, 90)
        if not found:
            return None
        from PIL import Image, ImageOps
        with Image.open(BytesIO(found[0])) as picture:
            picture = ImageOps.fit(picture.convert("RGB"), size, Image.Resampling.LANCZOS)
            out = BytesIO()
            picture.save(out, format="JPEG", quality=90)
            return out.getvalue()
    except Exception:
        log.exception("Gemini background failed; using the plain background")
        return None


def speech(lines: list[str], voice: str | None = None):
    """One Gemini voice clip per line, or None so the caller falls back to Kokoro for every line."""
    if not key() or not lines:
        return None
    names = models("GEMINI_TTS_MODEL", TTS_MODELS)
    voice = voice or os.getenv("GEMINI_VOICE", "Kore")
    try:
        import numpy as np
        clips = []
        for line in lines:
            found = None
            # Send only the script line. The 3.8 voices read any "say it warmly:" instruction out loud.
            while names and not found:  # a model that refuses is dropped for the rest of the lines
                found = _ask(names[0], {
                "contents": [{"parts": [{"text": line}]}],
                "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
                    "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}, 60)
                if not found:
                    names.pop(0)
            if not found:
                return None
            pcm = np.frombuffer(found[0], dtype="<i2").astype(np.float32) / 32768.0
            if pcm.size < RATE // 4 or float(np.abs(pcm).max()) < 0.01:
                log.warning("Gemini voice clip was empty or silent; using Kokoro")
                return None
            loudest = float(np.abs(pcm).max())
            if loudest > 0.89:  # Gemini 3.8 voices reach full scale; leave headroom so the clipping check passes
                pcm = pcm * (0.89 / loudest)
            clips.append(pcm)
        return clips, RATE
    except Exception:
        log.exception("Gemini voice failed; using Kokoro")
        return None
