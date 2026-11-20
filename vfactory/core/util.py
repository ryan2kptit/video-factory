"""Small shared helpers: hashing, atomic JSON/bytes writes, ffmpeg wrappers, .env loading.

Ported from phong302-pipeline/p302/common.py (2026-11-18). `short_hash` keeps the same algorithm
(sha1 of sorted-key JSON, first 10 hex chars) so the hashing behaviour is familiar, but cache keys
in the factory include provider names and are not meant to match the old work folders.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

FACTORY_ROOT = Path(__file__).resolve().parents[2]

# Colour: every encode is BT.709 limited range and tagged as such. RGB sources (cards, stills, overlays) are
# converted with the BT.709 matrix explicitly; ffmpeg's default for RGB->YUV is BT.601, which made phong302-pipeline's
# cream Sổ Mèo card (#FFF4E3) come out grey-green (231,228,207) once the file was tagged BT.709 (found 2026-11-20).
TO709 = "scale=out_color_matrix=bt709:out_range=tv"
COLOR_TAGS = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]


def say(msg: str) -> None:
    print(msg, flush=True)


def load_env(root: Path | None = None) -> None:
    """Load <factory>/.env into os.environ without printing anything. Existing variables win.
    VF_NO_DOTENV=1 turns this off (the test suite sets it, so tests can never pick up real keys)."""
    if os.environ.get("VF_NO_DOTENV"):
        return
    env = Path(root or FACTORY_ROOT) / ".env"
    if not env.exists():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env, override=False)
    except ImportError:  # minimal fallback parser
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def short_hash(obj, n: int = 10) -> str:
    data = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(data.encode("utf-8")).hexdigest()[:n]


def file_hash(path: Path, n: int = 10) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:n]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def atomic_write_bytes(path: Path, data: bytes) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    return path


def need_ffmpeg() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise SystemExit(f"Không tìm thấy {tool}. Cài bằng: brew install ffmpeg")


def run(cmd: list[str], quiet: bool = True) -> subprocess.CompletedProcess:
    """Run a command; on failure raise with the tail of stderr."""
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        tail = "\n".join(res.stderr.strip().splitlines()[-25:])
        raise RuntimeError(f"Command failed ({res.returncode}): {' '.join(map(str, cmd[:6]))} ...\n{tail}")
    if not quiet and res.stdout:
        sys.stdout.write(res.stdout)
    return res


def ffprobe_duration(path: Path) -> float:
    res = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True)
    return float(res.stdout.strip())


def ffprobe_video(path: Path) -> dict:
    res = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "stream=width,height,r_frame_rate,codec_name,pix_fmt:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True)
    d = json.loads(res.stdout)
    s = d["streams"][0] if d.get("streams") else {}
    s["duration"] = float(d.get("format", {}).get("duration", 0) or 0)
    return s


def deep_merge(base: dict, over: dict | None) -> dict:
    """Recursive dict merge, `over` wins. Lists and scalars are replaced, not merged. Keys starting with '_' in
    `over` (notes) are kept as-is."""
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out
