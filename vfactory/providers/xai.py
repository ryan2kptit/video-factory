"""xAI plugins: tts, image, video, vision, stt, llm.

Ported from phong302-pipeline/p302/xai_api.py (checked against docs.x.ai on 2026-11-13, per-call limits from
2026-11-18). Endpoints:
  POST /v1/tts                  text-to-speech (language, with_timestamps)
  POST /v1/stt                  speech-to-text
  POST /v1/images/generations   grok-imagine-image
  POST /v1/images/edits         same model, 1..5 reference images
  POST /v1/videos/generations   grok-imagine-video (async) + GET /v1/videos/{request_id}
  POST /v1/responses            Grok text/vision

Cost: `usage.cost_in_usd_ticks` when the API returns it (1 USD = 1e10 ticks), else the price table ("estimate").
The key (XAI_API_KEY) is read from the environment, sent only to api.x.ai, never printed. Asset downloads use a
separate request without the Authorization header.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import time
from pathlib import Path

import requests

from ..core.util import atomic_write_bytes, load_env
from .base import (ImageProvider, LLMProvider, STTProvider, TTSProvider, VideoProvider, VisionProvider)
from .registry import register

API = "https://api.x.ai/v1"
TICKS_PER_USD = 10_000_000_000

# Public prices, docs.x.ai pricing, measured 2026-11-13 (USD)
PRICE = {
    "tts_per_char": 15.0 / 1_000_000,
    "stt_per_hour": 0.10,
    "grok-imagine-image-2.0": 0.04,
    "grok-imagine-image-2.0:edit": 0.068,   # with reference images, measured
    "grok-imagine-image": 0.02,
    "grok-imagine-video-1.5": 0.0825,       # per second, measured (list $0.080)
    "grok-imagine-video-1.5-lite": 0.0315,  # per second at 720p, measured ($0.0225 at 480p)
    "grok-imagine-video": 0.050,
    "grok-4.7": (2.00 / 1e6, 6.00 / 1e6),   # input, output per token
    "grok-4.3": (1.25 / 1e6, 2.50 / 1e6),
    "vision_call_est": 0.03,
}

# Per-call limits in seconds by kind of call; override per kind in pack.json "api_limits".
LIMITS = {
    "default": {"connect": 15, "read": 120, "attempts": 3, "deadline": 420},
    "vision": {"connect": 15, "read": 240, "attempts": 2, "deadline": 540},
    "poll": {"connect": 10, "read": 30, "attempts": 2, "deadline": 75},
    "video_start": {"connect": 15, "read": 90, "attempts": 3, "deadline": 300},
    "image": {"connect": 15, "read": 300, "attempts": 2, "deadline": 660},
    "download": {"connect": 15, "read": 120, "attempts": 5, "deadline": 900},
}


class XAIError(RuntimeError):
    pass


class XAIGaveUp(XAIError):
    """A call hit its per-call limit (attempts or deadline) without an answer. Safe to retry later."""


def limits_for(kind: str, overrides: dict | None = None) -> dict:
    lim = {**LIMITS["default"], **LIMITS.get(kind, {})}
    if overrides:
        lim.update(overrides.get("default") or {})
        lim.update(overrides.get(kind) or {})
    return lim


def _sleep_until(seconds: float, t_end: float) -> None:
    time.sleep(max(0.0, min(seconds, t_end - time.monotonic() - 1)))


def _cost_from_usage(usage: dict | None) -> float | None:
    if usage and usage.get("cost_in_usd_ticks") is not None:
        return usage["cost_in_usd_ticks"] / TICKS_PER_USD
    return None


def data_uri(path: Path, max_side: int | None = None) -> str:
    path = Path(path)
    raw = path.read_bytes()
    ext = path.suffix.lstrip(".").lower().replace("jpg", "jpeg")
    if max_side:
        from PIL import Image

        im = Image.open(io.BytesIO(raw))
        if max(im.size) > max_side:
            im.thumbnail((max_side, max_side))
            buf = io.BytesIO()
            if im.mode in ("RGBA", "P"):
                im = im.convert("RGB")
            im.save(buf, format="JPEG", quality=92)
            raw, ext = buf.getvalue(), "jpeg"
    if ext not in ("png", "jpeg", "webp"):
        ext = "png"
    return f"data:image/{ext};base64," + base64.b64encode(raw).decode("ascii")


def download(url: str, dest: Path, limits: dict | None = None) -> Path:
    """Download a temporary asset URL right away (no auth header)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    lim = limits_for("download", limits)
    t_end = time.monotonic() + lim["deadline"]
    last = None
    for attempt in range(int(lim["attempts"])):
        left = t_end - time.monotonic()
        if left < 2:
            break
        try:
            with requests.get(url, stream=True, timeout=(lim["connect"], min(lim["read"], left))) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
                        if time.monotonic() > t_end:
                            raise requests.Timeout(f"download passed its {lim['deadline']} s deadline")
            tmp.replace(dest)
            return dest
        except requests.RequestException as e:
            last = e
            _sleep_until(2 ** attempt, t_end)
    raise XAIGaveUp(f"download failed ({lim['attempts']} attempts / {lim['deadline']} s limit): {last}")


class _Client:
    """Shared HTTP session per process (created on first paid call, so free commands never need the key)."""
    _session: requests.Session | None = None

    def __init__(self, limits: dict | None):
        self.limits = limits or {}

    @classmethod
    def session(cls) -> requests.Session:
        if cls._session is None:
            load_env()
            key = os.environ.get("XAI_API_KEY", "").strip()
            if not key:
                raise SystemExit("Thiếu XAI_API_KEY. Điền vào file .env (xem .env.example); đừng dán key vào chat.")
            s = requests.Session()
            s.headers.update({"Authorization": f"Bearer {key}"})
            cls._session = s
        return cls._session

    def req(self, method: str, path: str, kind: str = "default", **kw) -> requests.Response:
        """One API call with retries, bounded by LIMITS[kind]. Bodies must be bytes/JSON (not open files) so a retry
        sends the same body again."""
        url = API + path
        lim = limits_for(kind, self.limits)
        t0 = time.monotonic()
        t_end = t0 + lim["deadline"]
        last, tries = None, 0
        for attempt in range(int(lim["attempts"])):
            left = t_end - time.monotonic()
            if left < 2:
                break
            tries += 1
            try:
                r = self.session().request(method, url, timeout=(lim["connect"], min(lim["read"], left)), **kw)
            except requests.RequestException as e:
                last = f"{type(e).__name__}: {e}"
                _sleep_until(min(60, 2 ** attempt), t_end)
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code}: {r.text[:300]}"
                _sleep_until(float(r.headers.get("retry-after") or min(60, 2 ** (attempt + 1))), t_end)
                continue
            if r.status_code >= 400:
                raise XAIError(f"{method} {path} -> HTTP {r.status_code}: {r.text[:800]}")
            return r
        raise XAIGaveUp(f"{method} {path} gave up after {tries} attempt(s) in {time.monotonic() - t0:.0f} s "
                        f"(limit '{kind}': {lim['attempts']} x {lim['read']} s, {lim['deadline']} s total): {last}")


def _client(p) -> _Client:
    return _Client(p.ctx.limits)


@register("tts", "xai")
class XaiTTS(TTSProvider):
    info = {"timestamps": True, "uses_context": False, "final": False, "tag_syntax": "[chuckle] [sigh] <emphasis>"}

    def estimate(self, text: str = "", **kw) -> float:
        return len(text) * PRICE["tts_per_char"]

    def synthesize(self, text, *, seg_id, language, voice, speed=None, context=None, tag=""):
        est = self.estimate(text=text)
        self.ctx.guard.check(f"xAI TTS {seg_id}", est)
        body = {"text": text, "voice_id": voice, "language": language,
                "output_format": {"codec": "mp3", "sample_rate": 44100, "bit_rate": 192000}, "with_timestamps": True}
        if speed:
            body["speed"] = speed
        if self.settings.get("replace"):
            body["replace"] = self.settings["replace"]
        d = _client(self).req("POST", "/tts", json=body).json()
        self.ctx.ledger.add("tts", "tts", est, "estimate", voice=voice, chars=len(text), tag=tag)
        ts = d.get("audio_timestamps") or {}
        times = []
        for t in ts.get("graph_times", []):  # docs show both {start,end} and [start,end]
            times.append((float(t["start"]), float(t["end"])) if isinstance(t, dict) else (float(t[0]), float(t[1])))
        return {"audio": base64.b64decode(d["audio"]), "duration": d.get("duration"), "chars": ts.get("graph_chars", []),
                "times": times, "credits": None}


@register("stt", "xai")
class XaiSTT(STTProvider):
    info = {"word_timestamps": False}

    def transcribe(self, audio_path, *, language="vi", tag=""):
        self.ctx.guard.check("xAI STT", 0.005)
        files = {"file": (Path(audio_path).name, Path(audio_path).read_bytes(), "audio/mpeg")}
        d = _client(self).req("POST", "/stt", data={"language": language}, files=files).json()
        dur = float(d.get("duration") or 0)
        self.ctx.ledger.add("stt", "stt", dur / 3600 * PRICE["stt_per_hour"], "estimate", seconds=dur, tag=tag)
        return d


@register("image", "xai")
class XaiImage(ImageProvider):
    info = {"max_refs": 5, "ref_token": "<IMAGE_{i}>", "aspect_ratios": ["9:16", "16:9", "1:1"]}

    def estimate(self, n: int = 1, model: str = "grok-imagine-image-2.0", edit: bool = False, **kw) -> float:
        return n * PRICE.get(f"{model}:edit" if edit else model, PRICE.get(model, 0.04))

    def _images(self, path: str, body: dict, tag: str, edit: bool) -> list[bytes]:
        self.ctx.guard.check(f"xAI image {tag}", self.estimate(n=body["n"], model=body["model"], edit=edit))
        d = _client(self).req("POST", path, kind="image", json=body).json()
        out = []
        for item in d.get("data", []):
            if item.get("b64_json"):
                out.append(base64.b64decode(item["b64_json"]))
            elif item.get("url"):
                lim = limits_for("download", self.ctx.limits)
                rr = requests.get(item["url"], timeout=(lim["connect"], lim["read"]))
                rr.raise_for_status()
                out.append(rr.content)
        cost, src = _cost_from_usage(d.get("usage")), "api"
        if cost is None:
            cost, src = len(out) * PRICE.get(body["model"], 0.04), "estimate"
        self.ctx.ledger.add("image", body["model"], cost, src, n=len(out), tag=tag)
        if not out:
            raise XAIError(f"{path} returned no images (moderation?): {json.dumps(d)[:400]}")
        return out

    def generate(self, prompt, *, n, aspect_ratio, model, resolution, tag=""):
        body = {"model": model, "prompt": prompt, "n": n, "aspect_ratio": aspect_ratio, "resolution": resolution,
                "response_format": "b64_json"}
        return self._images("/images/generations", body, tag, edit=False)

    def edit(self, prompt, refs, *, n, aspect_ratio, model, resolution, tag=""):
        if not 1 <= len(refs) <= 5:
            raise ValueError("xAI image edit takes 1..5 reference images")
        body = {"model": model, "prompt": prompt, "n": n, "aspect_ratio": aspect_ratio, "resolution": resolution,
                "response_format": "b64_json"}
        uris = [{"url": data_uri(p, max_side=1536)} for p in refs]
        if len(uris) == 1:
            body["image"] = uris[0]
        else:
            body["images"] = uris
        return self._images("/images/edits", body, tag, edit=True)


@register("video", "xai")
class XaiVideo(VideoProvider):
    info = {"durations": [1, 15], "modes": ["i2v", "i2v+ref"], "resolutions": ["480p", "720p", "1080p"],
            "note": "reference-to-video is limited to 720p; image-to-video goes to 1080p"}

    def estimate(self, seconds: float = 0, model: str = "grok-imagine-video-1.5-lite", **kw) -> float:
        return seconds * PRICE.get(model, 0.08)

    def start(self, prompt, *, image, duration, resolution, aspect_ratio, model, reference_images=None):
        duration = int(max(1, min(15, round(duration))))
        body = {"model": model, "prompt": prompt, "duration": duration, "aspect_ratio": aspect_ratio,
                "resolution": resolution, "generate_audio": False}
        if image:
            body["image"] = {"url": data_uri(image, max_side=1920)}
        if reference_images:
            body["reference_images"] = [{"url": data_uri(p, max_side=1280)} for p in reference_images]
        return _client(self).req("POST", "/videos/generations", kind="video_start", json=body).json()["request_id"]

    def wait(self, job_id, *, tag, model, poll: float = 5.0, timeout: float = 1800):
        t0, stuck = time.time(), 0
        c = _client(self)
        while True:
            try:
                d = c.req("GET", f"/videos/{job_id}", kind="poll").json()
            except (XAIGaveUp, ValueError) as e:  # a stuck status poll is not a failed video
                stuck += 1
                if time.time() - t0 > timeout:
                    raise XAIGaveUp(f"video {job_id}: no status after {timeout:.0f}s ({stuck} stuck polls): {e}")
                time.sleep(poll)
                continue
            st = d.get("status")
            if st == "done":
                v = d.get("video") or {}
                if not v.get("url") or v.get("respect_moderation") is False:
                    raise XAIError(f"video {job_id} blocked by moderation or has no url")
                cost, src = _cost_from_usage(d.get("usage")), "api"
                m = d.get("model") or model
                if cost is None:
                    cost, src = float(v.get("duration") or 0) * PRICE.get(m, 0.08), "estimate"
                self.ctx.ledger.add("video", m, cost, src, seconds=v.get("duration"), request_id=job_id, tag=tag)
                return {"url": v["url"], "seconds": v.get("duration"), "raw": d}
            if st in ("failed", "expired"):
                err = d.get("error") or {}
                raise XAIError(f"video {job_id} {st}: {err.get('code')} {err.get('message')}")
            if time.time() - t0 > timeout:
                raise XAIError(f"video {job_id} timed out after {timeout}s (status={st})")
            time.sleep(poll)

    def download(self, result, dest):
        return download(result["url"], dest, self.ctx.limits)


def _responses_text(d: dict) -> str:
    text = ""
    for item in d.get("output", []):
        for c in item.get("content", []) or []:
            if c.get("type") == "output_text":
                text += c.get("text", "")
    return text


def _responses_cost(d: dict, model: str) -> tuple[float, str]:
    usage = d.get("usage") or {}
    cost = _cost_from_usage(usage)
    if cost is not None:
        return cost, "api"
    pin, pout = PRICE.get(model, PRICE["grok-4.7"])
    out_tok = (usage.get("output_tokens") or 0) + ((usage.get("output_tokens_details") or {}).get("reasoning_tokens") or 0)
    return (usage.get("input_tokens") or 0) * pin + out_tok * pout, "estimate"


def _json_from_text(text: str) -> dict:
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        raise XAIError(f"model returned no JSON: {text[:300]}")
    return json.loads(m.group(0))


@register("vision", "xai")
class XaiVision(VisionProvider):
    info = {"max_images": 10}

    def estimate(self, **kw) -> float:
        return PRICE["vision_call_est"]

    def ask_json(self, prompt, images, *, model="grok-4.7", tag=""):
        self.ctx.guard.check(f"Grok vision {tag}", self.estimate())
        content = [{"type": "input_image", "image_url": data_uri(p, max_side=1024), "detail": "high"} for p in images]
        content.append({"type": "input_text", "text": prompt})
        body = {"model": model, "input": [{"role": "user", "content": content}], "store": False, "temperature": 0}
        d = _client(self).req("POST", "/responses", kind="vision", json=body).json()
        cost, src = _responses_cost(d, model)
        self.ctx.ledger.add("vision", model, cost, src, images=len(images), tag=tag)
        return _json_from_text(_responses_text(d))


@register("llm", "xai")
class XaiLLM(LLMProvider):
    info = {"json": True}

    def estimate(self, **kw) -> float:
        return 0.05

    def complete_json(self, prompt, *, model="grok-4.7", tag=""):
        self.ctx.guard.check(f"Grok LLM {tag}", self.estimate())
        body = {"model": model, "input": [{"role": "user", "content": [{"type": "input_text", "text": prompt}]}],
                "store": False, "temperature": 0.7}
        d = _client(self).req("POST", "/responses", kind="vision", json=body).json()
        cost, src = _responses_cost(d, model)
        self.ctx.ledger.add("llm", model, cost, src, tag=tag)
        return _json_from_text(_responses_text(d))


def save_bytes(data: bytes, dest: Path) -> Path:
    return atomic_write_bytes(Path(dest), data)
