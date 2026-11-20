"""Optional step 0: the `llm` plugin drafts an episode spec from a short brief, in the pack's format.

The draft is saved as episodes/<slug>.draft.json. It cannot be run until a person reads it, fixes it and renames
it to <slug>.json; `vf validate` works on drafts. Writing guidance comes from the pack's `writer` block.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..core.config import Episode, Pack, validate
from ..core.ledger import Ledger, SpendGuard
from ..core.util import FACTORY_ROOT, say, write_json
from ..providers import registry
from ..providers.base import Ctx

PROMPT = """You write one episode of a short vertical video series as JSON.
Series: {series}. Channel language: {language}.
{premise}
Characters you can use (write them as [KEY] tokens inside image prompts and list their keys in "characters"):
<<CHARACTERS>>{characters}<</CHARACTERS>>
{rules}
Rules for the JSON:
- "segments": narrator lines, one per shot, numbers written as words, {max_segments} segments at most.
- "shots": each AI shot has "id", "segments" (ids), "characters", "image_prompt" starting with [STYLE] and describing a single still moment (no "then ..."), "motion" (static camera, hands keep holding what they hold, no finger gestures), optional "tag" (short on-screen label).
- Optional "reuse": "<shot id>" to reuse an earlier shot's clip; "animate": "still" for a free slow zoom on an empty scene.
- No text, letters or numbers in image prompts.
Return JSON only: {{"title": "...", "segments": [...], "shots": [...]}}
Brief:
<<BRIEF>>{brief}<</BRIEF>>
"""


def draft(pack: Pack, brief: str, slug: str, mock: bool = False, episode_no: int | None = None) -> Path:
    cfg = pack.cfg
    w = cfg.get("writer") or {}
    toks = {k: v for k, v in cfg.get("tokens", {}).items() if k != "STYLE" and not k.startswith("_")}
    run_dir = pack.runs_dir / "_drafts"
    ledger = Ledger(run_dir / "cost_ledger.jsonl")
    ctx = Ctx(ledger, SpendGuard(ledger, (cfg.get("budget") or {}).get("max_usd"), mock=mock), limits=cfg.get("api_limits") or {},
              tag=f"draft:{slug}", mock=mock, secrets_dir=FACTORY_ROOT / ".secrets")
    registry.load_plugins([FACTORY_ROOT / "plugins", pack.plugins_dir])
    llm = registry.create("llm", "mock" if mock else cfg["llm"]["provider"], ctx, cfg["llm"])
    prompt = PROMPT.format(series=cfg["channel"].get("series") or pack.name, language=cfg["channel"].get("language", "vi"),
                           premise=w.get("premise", ""), characters=", ".join(toks), rules="\n".join(w.get("rules", [])),
                           max_segments=w.get("max_segments", 14), brief=brief)
    if not mock:
        say(f"  gọi {llm.name} để viết nháp (ước tính ${llm.estimate():.2f})")
    d = llm.complete_json(prompt, model=cfg["llm"].get("model", ""), tag=f"draft:{slug}")
    spec = {"_draft": f"Bản nháp do {llm.name} viết từ brief: {brief}. Đọc, sửa, rồi đổi tên thành {slug}.json.",
            "spec_version": 1, "episode": episode_no, "series": cfg["channel"].get("series", ""),
            "title": d.get("title", ""), "segments": d.get("segments", []), "shots": d.get("shots", []),
            "publish": {"caption": d.get("caption", "")}}
    out = pack.episodes_dir / f"{slug}.draft.json"
    write_json(out, spec)
    errors, warns = validate(Episode(out, pack=pack, allow_draft=True), check_files=False)
    for e in errors:
        say(f"  LỖI trong nháp: {e}")
    for x in warns:
        say(f"  cảnh báo: {x}")
    return out
