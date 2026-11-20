"""Gate-1 lints, driven by the pack: narrator dialect words and video-motion rules.

Dialect: the narrator's VO should not use words from `voice.dialect.avoid` (Phòng 302: Southern words, the
narrator speaks Northern). Character lines in quotes on screen are not checked; the VO is.
Motion: rules learned on Phòng 302 (2026-11-13) about what image-to-video models get wrong.
"""
from __future__ import annotations

import re

from .timing import strip_tags


def dialect(ep) -> list[str]:
    avoid = (ep.cfg["voice"].get("dialect") or {}).get("avoid") or {}
    if not avoid:
        return []
    pats = [(re.compile(rf"(?<!\w){re.escape(k)}(?!\w)", re.I), k, v) for k, v in avoid.items() if not k.startswith("_")]
    out = []
    for s in ep.segments:
        text = strip_tags(s["text"])
        hits = [f"\"{k}\" → \"{v}\"" for p, k, v in pats if p.search(text)]
        if hits:
            out.append(f"{s['id']}: {', '.join(hits)}")
    return out


def motion(ep) -> list[str]:
    rules = ep.cfg["lint"].get("motion") or []
    out = []
    for sh in ep.ai_shots():
        m = sh.get("motion", "")
        for r in rules:
            if r.get("prompt") and not re.search(r["prompt"], sh.get("image_prompt", ""), re.I):
                continue
            if r.get("motion") and not re.search(r["motion"], m, re.I):
                continue
            out.append(f"shot {sh['id']}: {r['msg']} (\"{m}\")")
    return out
