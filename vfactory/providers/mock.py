"""Free offline stand-ins for every capability (`vf run --mock`). No network, no key, cost 0.

TTS uses the macOS voice "Linh" (or a sine tone) with evenly spread timestamps; images are flat frames labelled
with the shot; clips are slow zooms made by ffmpeg; vision gives fixed passing scores; publish writes the exact
request it would send to a file and pretends the post went through.
"""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ..core.util import COLOR_TAGS, TO709, ffprobe_duration, run, sha256_file, write_json
from .base import (ConvertProvider, ImageProvider, LLMProvider, PublishProvider, STTProvider, TTSProvider,
                   VideoProvider, VisionProvider)
from .registry import register

COLORS = [(255, 200, 150), (180, 200, 255), (200, 240, 200), (250, 220, 120), (230, 190, 240)]


def _font(ctx, size: int):
    fdir = ctx.extra.get("fonts_dir")
    if fdir:
        for f in sorted(Path(fdir).glob("*.ttf")):
            return ImageFont.truetype(str(f), size)
    return ImageFont.load_default()


@register("tts", "mock")
class MockTTS(TTSProvider):
    info = {"timestamps": True, "uses_context": False, "final": True}

    def synthesize(self, text, *, seg_id, language, voice, speed=None, context=None, tag=""):
        from ..text.timing import strip_tags

        with tempfile.TemporaryDirectory() as td:
            aiff, mp3 = Path(td) / "a.aiff", Path(td) / "a.mp3"
            if shutil.which("say") and not self.settings.get("sine"):
                subprocess.run(["say", "-v", self.settings.get("say_voice", "Linh"), "-r", "190", "-o", str(aiff),
                                strip_tags(text)], check=True)
                run(["ffmpeg", "-y", "-i", str(aiff), "-ar", "44100", "-b:a", "128k", str(mp3)])
            else:
                run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"sine=f=220:d={max(1, len(text) / 15):.2f}", str(mp3)])
            dur = ffprobe_duration(mp3)
            data = mp3.read_bytes()
        step = dur / max(1, len(text))
        self.ctx.ledger.add("tts", "mock", 0, "mock", tag=tag)
        return {"audio": data, "duration": dur, "chars": list(text),
                "times": [(i * step, (i + 1) * step) for i in range(len(text))], "credits": None}


@register("convert", "mock")
class MockConvert(ConvertProvider):
    info = {"keeps_timing": True}

    def convert(self, audio_path, *, settings, tag=""):
        self.ctx.ledger.add("sts", "mock", 0, "mock", tag=tag)
        return {"audio": Path(audio_path).read_bytes(), "credits": 0}


@register("image", "mock")
class MockImage(ImageProvider):
    info = {"max_refs": 5, "ref_token": "<IMAGE_{i}>"}
    n = 0

    def _frame(self, label: str, size) -> bytes:
        MockImage.n += 1
        im = Image.new("RGB", size, COLORS[MockImage.n % len(COLORS)])
        d = ImageDraw.Draw(im)
        d.text((40, size[1] // 2), label[:40], font=_font(self.ctx, 44), fill=(16, 16, 22))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()

    def generate(self, prompt, *, n, aspect_ratio, model="", resolution="", tag=""):
        size = (1365, 768) if aspect_ratio == "16:9" else (768, 1365)
        self.ctx.ledger.add("image", "mock", 0, "mock", tag=tag)
        return [self._frame(f"MOCK {tag.split(':')[-1]} #{i}", size) for i in range(n)]

    def edit(self, prompt, refs, *, n, aspect_ratio, model="", resolution="", tag=""):
        return self.generate(prompt, n=n, aspect_ratio=aspect_ratio, tag=tag)


@register("video", "mock")
class MockVideo(VideoProvider):
    info = {"durations": [1, 15], "modes": ["i2v", "i2v+ref"]}

    def start(self, prompt, *, image, duration, resolution="", aspect_ratio="", model="", reference_images=None):
        return json.dumps({"image": str(image), "duration": int(duration)})

    def wait(self, job_id, *, tag, model=""):
        j = json.loads(job_id)
        self.ctx.ledger.add("video", "mock", 0, "mock", seconds=j["duration"], tag=tag)
        return {"mock": j, "seconds": j["duration"]}

    def download(self, result, dest):
        j = result["mock"]
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        frames = int(j["duration"]) * 24
        run(["ffmpeg", "-y", "-loop", "1", "-i", j["image"], "-vf",
             f"scale=720:1280,zoompan=z='min(zoom+0.001,1.1)':d={frames}:s=720x1280:fps=24,{TO709},format=yuv420p",
             "-frames:v", str(frames), "-c:v", "libx264", "-preset", "veryfast", *COLOR_TAGS, str(dest)])
        return dest


@register("vision", "mock")
class MockVision(VisionProvider):
    def ask_json(self, prompt, images, *, model="", tag=""):
        self.ctx.ledger.add("vision", "mock", 0, "mock", images=len(images), tag=tag)
        k = max(1, len(images) - 1)
        return {"ok": True, "severity": 0, "issues": [], "notes": "mock",
                "candidates": [{"index": i, "face": 7, "outfit": 7, "style": 7, "scene": 7, "match": 7, "consistency": 7,
                                "usable": 7, "stray_text": False, "full_bleed": True, "notes": "mock"} for i in range(k)]}


@register("stt", "mock")
class MockSTT(STTProvider):
    def transcribe(self, audio_path, *, language="vi", tag=""):
        return {"text": self.settings.get("text", ""), "duration": ffprobe_duration(audio_path)}


@register("llm", "mock")
class MockLLM(LLMProvider):
    """Returns a small valid episode skeleton built from markers in the prompt (<<BRIEF>>, <<CHARACTERS>>)."""

    def complete_json(self, prompt, *, model="", tag=""):
        self.ctx.ledger.add("llm", "mock", 0, "mock", tag=tag)
        brief = (re.search(r"<<BRIEF>>(.*?)<</BRIEF>>", prompt, re.S) or [None, "Một ngày bình thường"])[1].strip()
        chars = [c.strip() for c in (re.search(r"<<CHARACTERS>>(.*?)<</CHARACTERS>>", prompt, re.S) or [None, ""])[1].split(",") if c.strip()]
        c0 = chars[0] if chars else None
        return {
            "title": brief[:40],
            "segments": [{"id": "v01", "text": f"Hôm nay kể chuyện này: {brief}"},
                         {"id": "v02", "text": "Rồi chuyện gì xảy ra tiếp theo?"},
                         {"id": "v03", "text": "Theo dõi để xem tập sau nhé."}],
            "shots": [{"id": "01", "segments": ["v01"], "characters": [c0] if c0 else [],
                       "image_prompt": f"[STYLE] {'[' + c0 + '] ' if c0 else ''}in a cozy room, calm expression",
                       "motion": "the character breathes slowly; camera static", "tag": brief[:30]},
                      {"id": "02", "segments": ["v02"], "image_prompt": "[STYLE] an empty room in the evening",
                       "animate": "still"},
                      {"id": "03", "segments": ["v03"], "reuse": "01"}],
        }


@register("publish", "mock")
class MockPublish(PublishProvider):
    info = {"platform": "mock", "audited": True}

    def login(self):
        return {"ok": True, "account": "mock"}

    def account(self):
        return {"nickname": "Tài khoản thử (mock)", "username": "mock.account", "avatar_url": "",
                "privacy_options": ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"],
                "comment_disabled": False, "duet_disabled": False, "stitch_disabled": False,
                "max_duration_s": 600, "can_post": True, "reason": ""}

    def post(self, video, *, caption, privacy, cover_ms, labels, interactions, tag=""):
        req = {"post_info": {"title": caption, "privacy_level": privacy, "video_cover_timestamp_ms": cover_ms,
                             "is_aigc": bool(labels.get("aigc")), "brand_organic_toggle": bool(labels.get("brand_organic")),
                             "brand_content_toggle": bool(labels.get("brand_content")),
                             "disable_comment": not interactions.get("comment", True),
                             "disable_duet": not interactions.get("duet", False),
                             "disable_stitch": not interactions.get("stitch", False)},
               "source_info": {"source": "FILE_UPLOAD", "video_size": Path(video).stat().st_size}}
        pid = "mock-" + sha256_file(video)[:12]
        out = self.ctx.extra.get("publish_dir")
        if out:
            write_json(Path(out) / "mock_request.json", req)
        self.ctx.ledger.add("publish", "mock", 0, "mock", publish_id=pid, tag=tag)
        return {"publish_id": pid, "request": req}

    def status(self, publish_id):
        return {"status": "PUBLISH_COMPLETE", "post_ids": [publish_id.replace("mock-", "")], "fail_reason": None}

    def post_url(self, account, post_id):
        return f"https://example.invalid/mock/{post_id}"
