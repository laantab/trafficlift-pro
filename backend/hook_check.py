"""Scores a video's spoken opening and its YouTube title before the video is made.

The rules are ported from the free youtube-agent-skill pack by Jake Schincariol (MIT licence,
github.com/Jakeschincariol/youtube-agent-skill): hookscore.py for the opening and title.py for the
title and cover pairing. They are rough checks, not predictions: a low score is a reason to write
the line again, a high score is not a promise of views.
"""
import re

HOOK_PASS = 55        # "workable" in the original tool; below this an opening is weak
TITLE_PASS = 70

_FILLER = {"basically", "actually", "literally", "just", "really", "very", "so", "kind", "sort", "like",
           "guys", "hey", "welcome", "today", "video", "subscribe", "channel"}
_VAGUE = {"amazing", "incredible", "insane", "crazy", "huge", "massive", "game", "changer", "secret",
          "powerful", "ultimate", "best", "revolutionary", "mind", "blowing", "unbelievable"}
_CONCRETE = re.compile(r"\b(\d[\d,.]*\s?(%|k|m|x|s|m|h)?|\$\d|\d+\s?(second|minute|hour|day|week|month|year)s?)\b", re.I)
_YOU = re.compile(r"\b(you|your|you're|youre|yourself)\b", re.I)
_STAKE = re.compile(r"\b(lose|lost|wasting|waste|quit|fail|broke|cost|risk|before|stop|never|die|dying|dead)\b", re.I)
_CURIOUS = re.compile(r"\b(why|how|what|which|until|before|but|nobody|almost|except|reason|actually)\b", re.I)


def _words(text):
    return re.findall(r"[a-z0-9'%$.]+", text.lower())


def _clamp(value):
    return max(0, min(100, value))


def hook_parts(text):
    text = str(text or "")
    words = _words(text)
    if not words:
        return {"specific": 0, "you": 0, "stakes": 0, "curiosity": 0, "length": 0}
    specific = (34 + len(_CONCRETE.findall(text)) * 22 - sum(w in _VAGUE for w in words) * 16
                - sum(w in _FILLER for w in words) * 5 + min(18, 6 * sum(1 for w in text.split()[1:] if w[:1].isupper())))
    you = 26 + len(_YOU.findall(text)) * 20 + (30 if _YOU.search(" ".join(text.split()[:6])) else 0)
    stakes = 22 + len(_STAKE.findall(text)) * 26 + (14 if _CONCRETE.search(text) else 0)
    curiosity = (24 + len(_CURIOUS.findall(text)) * 17 + (18 if text.strip().endswith("?") else 0)
                 - (18 if re.search(r"\b(because|so that|which means)\b", text, re.I) else 0))
    n = len(words)
    length = 100 if 9 <= n <= 24 else max(30, 100 - (9 - n) * 11) if n < 9 else max(10, 100 - (n - 24) * 7)
    return {"specific": _clamp(specific), "you": _clamp(you), "stakes": _clamp(stakes),
            "curiosity": _clamp(curiosity), "length": _clamp(length)}


def hook_score(text):
    """0-100: 60% the average of five properties and 40% the weakest, so one dead property shows."""
    parts = list(hook_parts(text).values())
    return round(0.6 * sum(parts) / len(parts) + 0.4 * min(parts))


_TITLE_VAGUE = {"amazing", "incredible", "insane", "crazy", "huge", "massive", "ultimate", "best", "powerful",
                "secret", "revolutionary", "mindblowing", "epic", "perfect", "complete", "everything"}
_STOP = {"the", "a", "an", "of", "for", "to", "in", "on", "and", "or", "is", "are", "with", "your", "you", "my", "i",
         "this", "that", "it", "how", "what", "why"}


def title_check(title, cover=""):
    """{'score': 0-100, 'issues': [...]} for a title and the cover words shown with it."""
    title = str(title or "").strip()
    issues, good = [], 0
    if len(title) > 60:
        issues.append("too long for a computer screen")
    else:
        good += 1
    if len(title) > 40:
        issues.append("cut short on a phone")
    if sum(1 for w in title.split() if len(w) > 2 and w.isupper()) > 2:
        issues.append("too many capital words")
    if any(w in _TITLE_VAGUE for w in re.findall(r"[a-z0-9']+", title.lower())):
        issues.append("a vague word")
    if re.search(r"\d", title):
        good += 1
    else:
        issues.append("no number or date")
    if title.endswith("?"):
        good += 1
    if cover:
        shared = (set(re.findall(r"[a-z0-9']+", title.lower())) - _STOP) & (set(re.findall(r"[a-z0-9']+", cover.lower())) - _STOP)
        if shared:
            issues.append("the cover repeats the title")
        else:
            good += 1
        if len(cover.split()) > 4:
            issues.append("too many cover words")
    return {"score": _clamp(100 - 14 * len(issues) + 4 * good), "issues": issues}
