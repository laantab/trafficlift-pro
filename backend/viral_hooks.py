"""Optional AI-written openings for campaign videos.

Only the spoken hook and the cover cue are written here. The product facts,
the demonstration detail and the closing line always come from what the owner
saved, so no new claim can enter a video. Without OPENAI_API_KEY this module
does nothing and the built-in openings are used.
"""
import json
import logging
import os
import re

log = logging.getLogger(__name__)

PROMPT = """You are writing the first seconds of a 15-second vertical video ad
for Pinterest, YouTube Shorts, TikTok and Reels.

PRODUCT: {name}
VERIFIED FACT (the next line of the video says this; do not restate or add to it): {feature}
OPENINGS ALREADY USED (write something clearly different): {earlier}

Write FIVE different options. Each option has:
- HOOK: one spoken opening line of 10 to 22 words. Say "you" or "your" in the first six words.
  Name what it costs the buyer to keep doing things the current way, or what they are about to
  waste. End on a question the video answers, and do not answer it in the same line.
- TITLE: a YouTube title of 50 characters or fewer, using different words from the cover text.
- COVER: 2 or 3 words of on-screen text that create curiosity.

RULES
- Talk like a real person telling a friend. No hype words such as "amazing" or "game-changer".
- Make no claim about the product. No prices, numbers, guarantees, results or "best".
- No hashtags, emoji, links or quotation marks.

Return only JSON: {{"options": [{{"hook": "...", "title": "...", "cover": "..."}}, ...]}}"""

_BLOCKED = re.compile(r"[\d$%#@<>{}\[\]\"“”]|https?:|www\.|\b(?:best|guarantee\w*|cure\w*|proven|free|"
                      r"amazing|game[- ]changer|miracle|risk[- ]free)\b", re.I)


def acceptable(text, most_words, most_chars):
    words = text.split()
    return (1 < len(words) <= most_words and len(text) <= most_chars and not _BLOCKED.search(text)
            and all(ch.isprintable() for ch in text))


def ask(prompt):
    from openai import OpenAI
    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"].strip(), timeout=25, max_retries=1)
    reply = client.chat.completions.create(
        model=os.getenv("OPENAI_MODEL", "gpt-4o"), temperature=0.9, max_tokens=120,
        response_format={"type": "json_object"},
        messages=[{"role": "user", "content": prompt}])
    return reply.choices[0].message.content or "{}"


def write(product, earlier=()):
    """Return the strongest {'hook','cover','title','score'} or None when the built-in opening should be used.

    Five options are asked for and each is scored by hook_check; the one with the strongest opening
    (then the strongest title) wins. A title that fails the screen is dropped, not the option."""
    if not os.getenv("OPENAI_API_KEY", "").strip():
        return None
    from backend import hook_check
    try:
        answer = json.loads(ask(PROMPT.format(name=product["name"], feature=product["feature"],
                                              earlier="; ".join(earlier[-12:]) or "none")))
        options = answer.get("options") if isinstance(answer.get("options"), list) else [answer]
    except Exception as error:
        log.warning("AI opening unavailable (%s %s); using a built-in opening", type(error).__name__,
                    getattr(error, "status_code", ""))
        return None
    used = {e.casefold() for e in earlier}
    best = None
    for option in options[:8]:
        try:
            hook = re.sub(r"\s+", " ", str(option["hook"])).strip()
            cover = re.sub(r"\s+", " ", str(option["cover"])).strip()
            title = re.sub(r"\s+", " ", str(option.get("title") or "")).strip()
        except (KeyError, TypeError):
            continue
        if not acceptable(hook, 24, 150) or not acceptable(cover, 4, 26) or hook.casefold() in used:
            continue
        if not acceptable(title, 12, 60):
            title = ""
        found = {"hook": hook, "cover": cover, "title": title, "score": hook_check.hook_score(hook)}
        rank = (found["score"], hook_check.title_check(title, cover)["score"] if title else -1)
        if best is None or rank > best[0]:
            best = (rank, found)
    return best[1] if best else None
