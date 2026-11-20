"""VO text helpers: speech tags, per-character timings, word timings, caption phrases, prompt tokens.

Ported verbatim (behaviour-wise) from phong302-pipeline/p302/text.py on 2026-11-20, so captions and on-screen
timings match the live pipeline frame for frame. Changes: `expand_prompt` takes the provider's reference-image
token format (xAI uses <IMAGE_0>), and `caption_phrases` limits come from the pack.
"""
from __future__ import annotations

import difflib
import re
import unicodedata

TAG_RE = re.compile(r"\[[a-z\- ]+\]|</?[a-z\-]+>", re.I)
PUNCT_BREAK = set(".?!…:;")
SOFT_BREAK = set(",")


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def to_tts_text(text: str, tag_map: dict[str, str] | None) -> str:
    """Apply the provider's tag map (e.g. ElevenLabs [chuckles] -> xAI [chuckle])."""
    out = nfc(text)
    for k, v in (tag_map or {}).items():
        out = out.replace(k, v)
    return out


def strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", TAG_RE.sub("", text)).strip()


def spoken_words(text: str) -> list[tuple[str, int, int]]:
    """Words (non-space runs) outside speech tags, with [start, end) char indices."""
    masked = list(text)
    for m in TAG_RE.finditer(text):
        for i in range(m.start(), m.end()):
            masked[i] = " "
    masked_s = "".join(masked)
    return [(m.group(0), m.start(), m.end()) for m in re.finditer(r"\S+", masked_s)]


def char_times(text: str, chars: list[str], times: list[tuple[float, float]], duration: float):
    """Per-character (start, end) aligned to `text`.

    If the provider's characters mirror the input one-for-one, use them; otherwise align with difflib and
    interpolate the gaps; with no timestamps at all, spread linearly over `duration`.
    """
    n = len(text)
    if chars and len(chars) == n and len(times) == n:
        return times
    if chars and times:
        n_src = min(len(chars), len(times))
        a = [c.lower() for c in text]
        b = [c.lower() for c in chars[:n_src]]
        sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
        mapped: list = [None] * n
        for blk in sm.get_matching_blocks():
            for k in range(blk.size):
                mapped[blk.a + k] = tuple(times[blk.b + k])
        known = [i for i, v in enumerate(mapped) if v is not None]
        if known:
            for i in range(n):
                if mapped[i] is None:
                    prev = max((k for k in known if k < i), default=None)
                    nxt = min((k for k in known if k > i), default=None)
                    if prev is None:
                        mapped[i] = (mapped[nxt][0], mapped[nxt][0])
                    elif nxt is None:
                        mapped[i] = (mapped[prev][1], mapped[prev][1])
                    else:
                        f = (i - prev) / (nxt - prev)
                        t = mapped[prev][1] + f * (mapped[nxt][0] - mapped[prev][1])
                        mapped[i] = (t, t)
            return mapped
    step = (duration or 1.0) / max(1, n)
    return [(i * step, (i + 1) * step) for i in range(n)]


def word_timings(text: str, ctimes) -> list[dict]:
    return [{"w": w, "a": a, "b": b, "start": ctimes[a][0], "end": ctimes[b - 1][1]} for w, a, b in spoken_words(text)]


def find_time(text: str, ctimes, needle: str) -> float | None:
    i = nfc(text).lower().find(nfc(needle).lower())
    if i < 0:
        return None
    return ctimes[i][0]


def caption_phrases(text: str, words: list[dict], replace: dict[str, str] | None, max_chars: int = 28,
                    max_words: int = 7, soft_min: int = 12) -> list[dict]:
    """Group timed words into short caption phrases.

    Multi-word keys of `replace` ("mười sáu triệu" -> "16 triệu") are merged into one token first so a phrase
    never splits them.
    """
    low = nfc(text).lower()
    spans = []
    for k in sorted(replace or {}, key=len, reverse=True):
        start = 0
        kl = nfc(k).lower()
        while True:
            i = low.find(kl, start)
            if i < 0:
                break
            if not any(i < e and i + len(kl) > s for s, e, _ in spans):
                spans.append((i, i + len(kl), replace[k]))
            start = i + len(kl)
    tokens = []
    i = 0
    while i < len(words):
        w = words[i]
        sp = next((s for s in spans if s[0] <= w["a"] < s[1]), None)
        if sp:
            j = i
            while j + 1 < len(words) and words[j + 1]["a"] < sp[1]:
                j += 1
            last = words[j]
            tail = text[sp[1]:last["b"]]  # punctuation after the key, e.g. "triệu."
            orig_first = text[w["a"]:sp[0]]
            rep = sp[2]
            # keep the case of the original first letter ("phòng ba lẻ hai" -> "phòng 302")
            if rep and text[sp[0]].islower() and rep[0].isupper():
                rep = rep[0].lower() + rep[1:]
            elif rep and text[sp[0]].isupper() and rep[0].islower():
                rep = rep[0].upper() + rep[1:]
            tokens.append({"w": orig_first + rep + tail, "start": w["start"], "end": last["end"]})
            i = j + 1
        else:
            tokens.append({"w": w["w"], "start": w["start"], "end": w["end"]})
            i += 1

    phrases, cur = [], []
    for t in tokens:
        cur.append(t)
        s = " ".join(x["w"] for x in cur)
        last_ch = t["w"][-1:]
        if last_ch in PUNCT_BREAK or len(s) >= max_chars or len(cur) >= max_words or (last_ch in SOFT_BREAK and len(s) > soft_min):
            phrases.append(cur)
            cur = []
    if cur:
        # avoid a dangling one-word phrase
        if phrases and len(cur) == 1 and len(" ".join(x["w"] for x in phrases[-1])) < max_chars:
            phrases[-1].extend(cur)
        else:
            phrases.append(cur)
    return [{"text": " ".join(x["w"] for x in p).replace("...", "…"), "start": p[0]["start"], "end": p[-1]["end"]}
            for p in phrases]


def merged_tokens(tokens: dict[str, str], addenda: dict[str, str] | None = None) -> dict[str, str]:
    """Pack tokens (verbatim) + token_addenda appended ("STYLE" with a space, others with ", ")."""
    out = {k: v for k, v in tokens.items() if not k.startswith("_")}
    for k, v in (addenda or {}).items():
        if k.startswith("_") or k not in out:
            continue
        out[k] = f"{out[k]} {v}" if k == "STYLE" else f"{out[k]}, {v}"
    return out


def expand_prompt(prompt: str, tokens: dict[str, str], ref_index: dict[str, int] | None = None,
                  ref_token: str = "<IMAGE_{i}>") -> str:
    """Replace [STYLE], [MEO]... with pack text. With ref_index ({"MEO": 0}) a character token also points at its
    reference image in the provider's own syntax: "<desc> (the same character as in <IMAGE_0>, ...)"."""
    def sub(m):
        key = m.group(1)
        if key not in tokens:
            return m.group(0)
        desc = tokens[key]
        if ref_index and key in ref_index:
            return f"{desc} (the same character as in {ref_token.format(i=ref_index[key])}, same face, outfit and colors)"
        return desc

    return re.sub(r"\[([A-Z_]+)\]", sub, prompt)
