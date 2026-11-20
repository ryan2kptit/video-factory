"""Provider plugin interfaces, one per capability.

The core only talks to capabilities (tts, convert, image, video, vision, stt, llm, publish), never to a vendor.
A plugin is a class that subclasses one of these, sets `name`, declares what it can do in `info`, and is
registered with @register(capability, name) (see registry.py). Every paid call must:
  1. call self.ctx.guard.check(what, est_usd, est_credits) first (budget guard; raises before anything is sent),
  2. record the real cost with self.ctx.ledger.add(kind, model, cost_usd, source, **detail).
Plugins never print or log API keys. Keys come from os.environ (loaded from the factory's .env).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.ledger import Ledger, SpendGuard


@dataclass
class Ctx:
    """What a provider gets from the run: ledger, budget guard, API limits, a tag prefix for ledger rows."""
    ledger: Ledger
    guard: SpendGuard
    limits: dict = field(default_factory=dict)
    tag: str = ""
    mock: bool = False
    secrets_dir: Path | None = None
    extra: dict = field(default_factory=dict)


class Provider:
    capability = ""
    name = ""
    info: dict[str, Any] = {}

    def __init__(self, ctx: Ctx, settings: dict | None = None):
        self.ctx = ctx
        self.settings = dict(settings or {})

    def estimate(self, **kw) -> float:
        """USD estimate for one call with these arguments (0 if unknown or free)."""
        return 0.0


class TTSProvider(Provider):
    """Text -> speech with per-character timestamps.
    info: timestamps (bool), uses_context (bool: needs neighbour text, part of the cache key), final (bool: the
    output is already the narrator's final voice, skip `convert`), tag_syntax (e.g. "[chuckle]")."""
    capability = "tts"

    def synthesize(self, text: str, *, seg_id: str, language: str, voice: str | None, speed: float | None = None,
                   context: dict | None = None, tag: str = "") -> dict:
        """-> {"audio": bytes (mp3), "chars": [str], "times": [(start, end)], "duration": float|None, "credits": int|None}"""
        raise NotImplementedError


class ConvertProvider(Provider):
    """Audio -> audio in another timbre, same words and timing (speech-to-speech / voice changer)."""
    capability = "convert"

    def convert(self, audio_path: Path, *, settings: dict, tag: str = "") -> dict:
        """-> {"audio": bytes (mp3), "credits": int|None}"""
        raise NotImplementedError


class ImageProvider(Provider):
    """info: max_refs (int), ref_token (format string for pointing at reference i, e.g. "<IMAGE_{i}>")."""
    capability = "image"

    def generate(self, prompt: str, *, n: int, aspect_ratio: str, model: str, resolution: str, tag: str = "") -> list[bytes]:
        raise NotImplementedError

    def edit(self, prompt: str, refs: list[Path], *, n: int, aspect_ratio: str, model: str, resolution: str,
             tag: str = "") -> list[bytes]:
        raise NotImplementedError


class VideoProvider(Provider):
    """Async image-to-video. info: durations ([min, max] whole seconds), modes (["i2v", "i2v+ref"])."""
    capability = "video"

    def start(self, prompt: str, *, image: Path | None, duration: int, resolution: str, aspect_ratio: str, model: str,
              reference_images: list[Path] | None = None) -> str:
        """Start a job, return its id. The caller saves the id before waiting, so an interrupted run resumes it."""
        raise NotImplementedError

    def wait(self, job_id: str, *, tag: str, model: str) -> dict:
        """Block until done. -> {"url": str} or {"path": str}, plus "seconds". Records the cost."""
        raise NotImplementedError

    def download(self, result: dict, dest: Path) -> Path:
        raise NotImplementedError


class VisionProvider(Provider):
    capability = "vision"

    def ask_json(self, prompt: str, images: list[Path], *, model: str, tag: str = "") -> dict:
        raise NotImplementedError


class STTProvider(Provider):
    capability = "stt"

    def transcribe(self, audio_path: Path, *, language: str, tag: str = "") -> dict:
        """-> {"text": str, "words": [{"w", "start", "end"}] (optional)}"""
        raise NotImplementedError


class LLMProvider(Provider):
    capability = "llm"

    def complete_json(self, prompt: str, *, model: str, tag: str = "") -> dict:
        raise NotImplementedError


class PublishProvider(Provider):
    """Posting to a platform. The core never calls post() without a consent record made by a person
    (review page or `vf publish approve`) for this exact video file."""
    capability = "publish"

    def login(self) -> dict:
        raise NotImplementedError

    def account(self) -> dict:
        """-> {"nickname", "username", "avatar_url", "privacy_options": [str], "comment_disabled", "duet_disabled",
        "stitch_disabled", "max_duration_s", "can_post": bool, "reason": str}"""
        raise NotImplementedError

    def post(self, video: Path, *, caption: str, privacy: str, cover_ms: int, labels: dict, interactions: dict,
             tag: str = "") -> dict:
        """-> {"publish_id": str}"""
        raise NotImplementedError

    def status(self, publish_id: str) -> dict:
        """-> {"status": "PROCESSING" | "PUBLISH_COMPLETE" | "FAILED", "post_ids": [str], "fail_reason": str|None}"""
        raise NotImplementedError

    def post_url(self, account: dict, post_id: str) -> str:
        return ""
