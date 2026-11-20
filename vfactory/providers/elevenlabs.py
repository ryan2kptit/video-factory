"""ElevenLabs plugins: tts (eleven_v4 via text-to-dialogue) and convert (speech-to-speech / Voice Changer).

Ported from phong302-pipeline/p302/elevenlabs.py (docs checked 2026-11-14). ElevenLabs bills credits, not USD:
ledger rows carry `credits` and cost_usd 0. The key (ELEVENLABS_API_KEY) is only sent to api.elevenlabs.io.

Licence note (Phòng 302, 2026-11-15): only audio generated while the account is on a paid plan may be used
commercially. Upgrading later does not cover audio made on the free plan.
"""
from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path

import requests

from ..core.util import load_env, read_json, write_json, FACTORY_ROOT
from .base import ConvertProvider, TTSProvider
from .registry import register

API = "https://api.elevenlabs.io"
LIMITS = {"connect": 15, "read": 180, "attempts": 3, "deadline": 600}
STS_CREDITS_PER_MIN = 1000


class ElevenLabsError(RuntimeError):
    pass


class _Client:
    _session: requests.Session | None = None

    @classmethod
    def session(cls) -> requests.Session:
        if cls._session is None:
            load_env()
            key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
            if not key:
                raise SystemExit("Thiếu ELEVENLABS_API_KEY. Điền vào file .env (xem .env.example); đừng dán key vào chat.")
            s = requests.Session()
            s.headers.update({"xi-api-key": key})
            cls._session = s
        return cls._session

    def req(self, method: str, path: str, **kw) -> requests.Response:
        lim = LIMITS
        t0 = time.monotonic()
        t_end = t0 + lim["deadline"]
        last = None
        for attempt in range(lim["attempts"]):
            left = t_end - time.monotonic()
            if left < 2:
                break
            try:
                r = self.session().request(method, API + path, timeout=(lim["connect"], min(lim["read"], left)), **kw)
            except requests.RequestException as e:
                last = f"{type(e).__name__}: {e}"
                time.sleep(max(0.0, min(2 ** attempt, t_end - time.monotonic() - 1)))
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code}: {r.text[:300]}"
                time.sleep(max(0.0, min(30, 2 ** (attempt + 1), t_end - time.monotonic() - 1)))
                continue
            if r.status_code >= 400:
                raise ElevenLabsError(f"{method} {path} -> HTTP {r.status_code}: {r.text[:600]}")
            return r
        raise ElevenLabsError(f"{method} {path} gave up after {time.monotonic() - t0:.0f} s: {last}")

    def find_voice(self, name: str, fallback_id: str | None = None) -> dict:
        vs = self.req("GET", "/v1/voices").json().get("voices", [])
        low = name.lower()
        for v in vs:
            if v.get("name", "").lower() == low:
                return v
        for v in vs:
            if v.get("name", "").lower().startswith(low.split(" - ")[0]):
                return v
        for v in vs:
            if fallback_id and v.get("voice_id") == fallback_id:
                return v
        raise ElevenLabsError(f"voice '{name}' not found in this account ({len(vs)} voices)")


def resolve_voice_id(settings: dict, cache_file: Path) -> str:
    """Confirm the configured voice against the account once (GET /v1/voices); cached in the pack."""
    name = settings.get("voice_name") or settings.get("voice")
    if not name:
        return settings["voice_id"]
    cache = read_json(cache_file) if cache_file.exists() else {}
    if name in cache:
        return cache[name]["voice_id"]
    try:
        v = _Client().find_voice(name, settings.get("voice_id"))
    except ElevenLabsError:
        if not settings.get("voice_id"):
            raise
        v = {"voice_id": settings["voice_id"], "name": name, "category": "library"}  # Voice Library voice, by ID
    cache[name] = {"voice_id": v["voice_id"], "name": v.get("name"), "category": v.get("category")}
    write_json(cache_file, cache)
    return v["voice_id"]


def _credits(r: requests.Response, fallback: int | None) -> int | None:
    c = r.headers.get("character-cost") or r.headers.get("x-character-count")
    return int(c) if c and str(c).isdigit() else fallback


@register("tts", "elevenlabs")
class ElevenTTS(TTSProvider):
    """eleven_v4 through POST /v1/text-to-dialogue/with-timestamps (one speaker). Neighbour text is sent as
    previous_text/future_text for continuity, so it is part of the cache key (uses_context)."""
    info = {"timestamps": True, "uses_context": True, "final": True, "tag_syntax": "[chuckles] [sighs]", "billing": "credits"}

    def synthesize(self, text, *, seg_id, language, voice, speed=None, context=None, tag=""):
        s = self.settings
        self.ctx.guard.check(f"ElevenLabs TTS {seg_id}", 0.0, est_credits=len(text))
        vid = resolve_voice_id({**s, "voice_name": s.get("voice_name") or voice}, self.ctx.extra.get("voice_cache",
                               FACTORY_ROOT / "runs" / "voice_resolved.json"))
        body = {"inputs": [{"text": text, "voice_id": vid}], "model_id": s.get("model", "eleven_v4"), "language_code": language,
                "settings": {"stability": s.get("stability", 0.5), "similarity": s.get("similarity", 0.75)}}
        ctx = context or {}
        if ctx.get("prev"):
            body["previous_text"] = ctx["prev"][-100:]
        if ctx.get("next"):
            body["future_text"] = ctx["next"][:100]
        r = _Client().req("POST", "/v1/text-to-dialogue/with-timestamps", params={"output_format": "mp3_44100_128"}, json=body)
        d = r.json()
        al = d.get("alignment") or d.get("normalized_alignment") or {}
        credits = _credits(r, len(text))
        self.ctx.ledger.add("tts", f"elevenlabs:{body['model_id']}", 0.0, "credits", credits=credits, chars=len(text),
                            endpoint="text-to-dialogue", voice=vid, tag=tag)
        return {"audio": base64.b64decode(d["audio_base64"]), "chars": al.get("characters", []),
                "times": list(zip(al.get("character_start_times_seconds", []), al.get("character_end_times_seconds", []))),
                "duration": None, "credits": credits}


@register("convert", "elevenlabs")
class ElevenConvert(ConvertProvider):
    """Voice Changer: keeps the source read's words, tones and timing; changes the timbre. ~1,000 credits/minute."""
    info = {"keeps_timing": True, "billing": "credits", "credits_per_min": STS_CREDITS_PER_MIN}

    def convert(self, audio_path, *, settings, tag=""):
        from ..core.util import ffprobe_duration

        s = {**self.settings, **settings}
        est = int(ffprobe_duration(audio_path) / 60 * STS_CREDITS_PER_MIN) + 1
        self.ctx.guard.check(f"ElevenLabs Voice Changer {tag}", 0.0, est_credits=est)
        vid = resolve_voice_id(s, self.ctx.extra.get("voice_cache", FACTORY_ROOT / "runs" / "voice_resolved.json"))
        model = s.get("model", "eleven_multilingual_sts_v2")
        data = {"model_id": model, "remove_background_noise": "false",
                "voice_settings": json.dumps({"stability": s.get("stability", 0.5), "similarity_boost": s.get("similarity", 0.75)})}
        audio = Path(audio_path).read_bytes()  # bytes, not an open file: a retry would otherwise upload an empty file
        last = None
        for path in (f"/v1/speech-to-speech/{vid}", f"/v1/voice-changer/{vid}"):
            try:
                r = _Client().req("POST", path, params={"output_format": "mp3_44100_128"}, data=data,
                                  files={"audio": (Path(audio_path).name, audio)})
                break
            except ElevenLabsError as e:
                if "HTTP 404" not in str(e):
                    raise
                last = e
        else:
            raise last
        credits = _credits(r, None)
        self.ctx.ledger.add("sts", f"elevenlabs:{model}", 0.0, "credits", credits=credits or 0,
                            endpoint="speech-to-speech", voice=vid, tag=tag)
        return {"audio": r.content, "credits": credits}
