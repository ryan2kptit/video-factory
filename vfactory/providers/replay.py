"""Replay TTS: use voice lines that already exist instead of generating them.

A replay folder holds <segment_id>.mp3 and <segment_id>.json ({"text", "chars", "times"}) for each segment.
Uses: a narrator you recorded yourself, a voice made in another tool, or (for tests) the approved voice of a
phong302-pipeline episode, so the factory's timeline can be compared with the live one frame for frame.
The output is treated as the final narrator voice (no `convert` step); `tempo` still applies.
"""
from __future__ import annotations

from pathlib import Path

from ..core.util import read_json
from ..text.timing import nfc
from .base import TTSProvider
from .registry import register


@register("tts", "replay")
class ReplayTTS(TTSProvider):
    info = {"timestamps": True, "uses_context": False, "final": True, "free": True}

    def synthesize(self, text, *, seg_id, language, voice, speed=None, context=None, tag=""):
        d = Path(self.settings["dir"])
        mp3, meta = d / f"{seg_id}.mp3", d / f"{seg_id}.json"
        if not (mp3.exists() and meta.exists()):
            raise SystemExit(f"Replay: thiếu {mp3.name} hoặc {meta.name} trong {d}")
        m = read_json(meta)
        if self.settings.get("strict_text", True) and nfc(m.get("text", "")) != nfc(text):
            raise SystemExit(f"Replay {seg_id}: lời trong file tập khác lời của bản giọng có sẵn.\n"
                             f"  file tập: {text}\n  bản giọng: {m.get('text')}")
        self.ctx.ledger.add("tts", "replay", 0, "mock", tag=tag)
        return {"audio": mp3.read_bytes(), "chars": m.get("chars", []), "times": [tuple(t) for t in m.get("times", [])],
                "duration": None, "credits": None, "text": m.get("text")}
