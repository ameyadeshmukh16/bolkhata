"""Spoken number words (en/hi/mr, romanised + Devanagari) for transcript-vs-argument agreement."""
import re

WORDS = {
    # English
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "twelve": 12, "fifteen": 15, "twenty": 20, "twentyfive": 25, "fifty": 50,
    # Hindi / Hinglish
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "chhe": 6, "chhah": 6, "che": 6,
    "saat": 7, "aath": 8, "nau": 9, "das": 10, "barah": 12, "pandrah": 15, "bees": 20, "pachas": 50,
    # Marathi
    "don": 2, "tin": 3, "chaar_": 4, "pach": 5, "saha": 6, "sahaa": 6, "sat": 7, "aat": 8, "nau_": 9, "daha": 10,
    "bara": 12, "pandhra": 15, "vees": 20, "pannas": 50,
    # Devanagari
    "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पाच": 5, "पाँच": 5, "सहा": 6, "छह": 6, "सात": 7, "आठ": 8, "नऊ": 9, "नौ": 9,
    "दहा": 10, "दस": 10, "बारा": 12, "पंधरा": 15, "वीस": 20, "पन्नास": 50, "दोन": 2,
}


def numbers_in(text):
    """All quantities heard in a transcript fragment: digits and number words."""
    out = [int(m) for m in re.findall(r"\d+", text)]
    for tok in re.findall(r"[\wऀ-ॿ]+", text.lower()):
        if tok in WORDS:
            out.append(WORDS[tok])
    return out


def last_number(text):
    """Self-corrections ('paanch... nahi, saha') mean the LAST number wins."""
    nums = numbers_in_order(text)
    return nums[-1] if nums else None


def numbers_in_order(text):
    out = []
    for tok in re.findall(r"\d+|[\wऀ-ॿ]+", text.lower()):
        if tok.isdigit():
            out.append(int(tok))
        elif tok in WORDS:
            out.append(WORDS[tok])
    return out


def agrees(heard_text, qty):
    """True if the final number heard equals the extracted quantity (or no number was heard)."""
    n = last_number(heard_text or "")
    return n is None or n == qty


CORRECTION_WORDS = {"nahi", "nahin", "nako", "nahee", "no", "sorry", "actually", "matlab", "mhanje", "नहीं", "नही", "नको", "नाही", "मतलब", "म्हणजे"}


def spoken_correction(heard_text, qty):
    """If one phrase holds 'N ... <correction word> ... M' and M == qty, return N (the superseded value).
    Requires a correction word between the last two numbers, so 'paanch biscuit, teen chocolate' is not a correction."""
    toks = re.findall(r"\d+|[\wऀ-ॿ]+", (heard_text or "").lower())
    seq = []  # ('n', value) or ('c',) in spoken order
    for t in toks:
        if t.isdigit():
            seq.append(("n", int(t)))
        elif t in WORDS:
            seq.append(("n", WORDS[t]))
        elif t in CORRECTION_WORDS:
            seq.append(("c",))
    nums_idx = [i for i, x in enumerate(seq) if x[0] == "n"]
    if len(nums_idx) < 2:
        return None
    a, b = nums_idx[-2], nums_idx[-1]
    if seq[b][1] != qty or seq[a][1] == qty:
        return None
    return seq[a][1] if any(x[0] == "c" for x in seq[a + 1:b]) else None
