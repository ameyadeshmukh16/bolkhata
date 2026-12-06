"""Shop and SKU resolver: aliases, transliteration folding, phonetic key, fuzzy score.
Deterministic. Returns scores so the workflow can decide accept / confirm / clarify."""
import difflib
import re
import unicodedata

from .db import jl

ACCEPT = 0.88      # accept without asking
CONFIRM = 0.65     # ask a yes/no confirmation with the best candidate
AMBIGUITY_GAP = 0.08

_DEV = {  # minimal Devanagari -> Roman folding (aliases are also seeded in Devanagari)
    "अ": "a", "आ": "a", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ट": "t", "ठ": "th",
    "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n", "प": "p", "फ": "f",
    "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ं": "n", "ँ": "n",
    "्": "", "ळ": "l",
}


def fold(text):
    """Roman phonetic key: lowercase, Devanagari folded, vowel length and w/v, double letters collapsed."""
    t = unicodedata.normalize("NFC", (text or "").lower())
    t = "".join(_DEV.get(ch, ch) for ch in t)
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    t = t.replace("w", "v").replace("ph", "f").replace("kh", "k").replace("sh", "s").replace("ee", "i").replace("oo", "u")
    t = re.sub(r"(.)\1+", r"\1", t)
    t = re.sub(r"\b(store|stores|shop|mart|general|kirana|kiraana)\b", lambda m: m.group(0), t)
    return re.sub(r"\s+", " ", t).strip()


def _score(query, alias):
    q, a = fold(query), fold(alias)
    if not q or not a:
        return 0.0
    if q == a:
        return 1.0
    ratio = difflib.SequenceMatcher(None, q, a).ratio()
    q_tokens, a_tokens = set(q.split()), set(a.split())
    if q_tokens and q_tokens <= a_tokens:      # every spoken word is in the alias
        ratio = max(ratio, 0.80 + 0.15 * len(q_tokens) / len(a_tokens))
    return ratio


def _rank(rows, query):
    ranked = []
    for r in rows:
        names = [r["name"]] + (jl(r["aliases"]) or [])
        ranked.append((max(_score(query, n) for n in names), r))
    ranked.sort(key=lambda x: -x[0])
    return ranked


def _decide(ranked, kind):
    if not ranked or ranked[0][0] < CONFIRM:
        return {"status": "not_found", "kind": kind, "candidates": []}
    top_score, top = ranked[0]
    cands = [{"id": r["id"], "name": r["name"], "score": round(s, 3)} for s, r in ranked[:3] if s >= CONFIRM]
    close = [c for c in cands if top_score - c["score"] < AMBIGUITY_GAP]
    if len(close) > 1:
        return {"status": "ambiguous", "kind": kind, "candidates": close}
    if top_score >= ACCEPT:
        return {"status": "resolved", "kind": kind, "id": top["id"], "name": top["name"], "score": round(top_score, 3)}
    return {"status": "confirm", "kind": kind, "candidates": cands[:1]}


def resolve_retailer(conn, spoken):
    return _decide(_rank(conn.execute("SELECT * FROM retailers").fetchall(), spoken), "retailer")


def resolve_sku(conn, spoken):
    return _decide(_rank(conn.execute("SELECT * FROM skus").fetchall(), spoken), "sku")
