"""Feedback mining: what people asked that Clerk of Works couldn't do.

Every job planned as "missing skill", and every plan the PM rejected with "Not right", is logged.
Similar requests are grouped by their key words, and the most frequent groups are offered
as suggested new skills (one click opens the Skill Builder with the question filled in).
"""
from __future__ import annotations

import re

STOP = {"which", "what", "the", "with", "next", "week", "this", "and", "for", "are", "any", "our", "does", "do",
        "also", "have", "has", "still", "who", "that", "they", "from", "there", "been", "into", "them", "their",
        "please", "can", "you", "tell", "show", "list", "give", "all", "every", "how", "many", "much", "is", "a",
        "an", "of", "to", "in", "on", "me", "my", "we", "us", "it", "be", "will", "would", "should", "get", "find"}


def keywords(text: str) -> list[str]:
    words = [w.rstrip("s") if len(w) > 4 else w for w in re.findall(r"[a-z0-9]+", text.lower())]
    return sorted({w for w in words if len(w) > 2 and w not in STOP})


def note(store, text: str, why: str, job_id: str, day: int):
    items = store.get_setting("unanswered", []) or []
    items.append({"text": text, "why": why, "job_id": job_id, "day": day, "keywords": keywords(text)})
    store.set_setting("unanswered", items[-200:])
    store.log("procura", "unanswered_question", {"text": text[:200], "why": why}, job_id)


def _similar(a: list[str], b: list[str]) -> bool:
    A, B = set(a), set(b)
    return bool(A and B) and len(A & B) / min(len(A), len(B)) >= 0.6


def groups(store) -> list[dict]:
    """Group similar requests; most asked first."""
    out: list[dict] = []
    for it in store.get_setting("unanswered", []) or []:
        g = next((g for g in out if _similar(g["keywords"], it["keywords"])), None)
        if g is None:
            g = {"example": it["text"], "keywords": it["keywords"], "count": 0, "asks": [], "why": set()}
            out.append(g)
        g["count"] += 1
        g["asks"].append({"text": it["text"], "job_id": it["job_id"], "day": it["day"]})
        g["why"].add(it["why"])
    for g in out:
        g["why"] = sorted(g["why"])
        g["suggest"] = g["count"] >= 2
    return sorted(out, key=lambda g: -g["count"])
