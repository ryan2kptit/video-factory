"""Free checks on the finished MP4 before the final gate: format, length, loudness, caption safe zones.
Writes review/final_check.md. Warnings are advice for the person approving; they never block."""
from __future__ import annotations

import re
import subprocess

from ..core.util import ffprobe_video, read_json
from ..render import overlays as ov
from ..text.timing import nfc


def loudness(path) -> float | None:
    res = subprocess.run(["ffmpeg", "-nostats", "-i", str(path), "-af", "ebur128=framelog=quiet", "-f", "null", "-"],
                         capture_output=True, text=True)
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", res.stderr)
    return float(m[-1]) if m else None


def run(r, final, tl: dict) -> dict:
    cfg, look = r.cfg, r.look
    q = cfg["qa"]["final"]
    info = ffprobe_video(final)
    warns, measured = [], {}
    fps_s = info.get("r_frame_rate", "0/1")
    num, den = (fps_s.split("/") + ["1"])[:2]
    fps = float(num) / float(den or 1)
    measured.update({"width": info.get("width"), "height": info.get("height"), "fps": round(fps, 3),
                     "codec": info.get("codec_name"), "pix_fmt": info.get("pix_fmt"), "seconds": round(info["duration"], 2)})
    if (info.get("width"), info.get("height")) != (look.W, look.H):
        warns.append(f"kích thước {info.get('width')}x{info.get('height')}, pack muốn {look.W}x{look.H}")
    if abs(fps - look.fps) > 0.01:
        warns.append(f"fps {fps:.2f}, pack muốn {look.fps}")
    if info.get("codec_name") != "h264" or info.get("pix_fmt") != "yuv420p":
        warns.append(f"mã hoá {info.get('codec_name')}/{info.get('pix_fmt')}, nên là h264/yuv420p")
    lo, hi = q.get("duration_s", [15, 180])
    if not lo <= info["duration"] <= hi:
        warns.append(f"dài {info['duration']:.1f} giây, ngoài khoảng {lo}–{hi} giây của pack")
    lufs = loudness(final)
    measured["lufs"] = lufs
    target = float(cfg["look"].get("loudness_lufs", -16))
    if lufs is None:
        warns.append("không đo được độ to")
    elif abs(lufs - target) > float(q.get("lufs_tolerance", 2.0)):
        warns.append(f"độ to {lufs:.1f} LUFS, mục tiêu {target:.0f} LUFS")
    L = look.L
    if L["caption_bottom"] > look.H - int(q.get("bottom_safe_px", 330)):
        warns.append(f"phụ đề kết thúc ở y={L['caption_bottom']}, lấn vào vùng nút bấm dưới đáy TikTok")
    if L["header_y"] < int(q.get("top_safe_px", 80)):
        warns.append(f"header ở y={L['header_y']}, sát mép trên")
    ev_file = r.ep.work / "overlay_events.json"
    if ev_file.exists():
        f = look.font("caption", L["caption_size"])
        long_caps = sorted({e["text"] for e in read_json(ev_file) if e["kind"] == "caption"
                            and len(ov.wrap(nfc(e["text"]), f, L["caption_width"], stroke=L["caption_stroke"])) > 2})
        measured["captions_over_2_lines"] = len(long_caps)
        for t in long_caps[:5]:
            warns.append(f"phụ đề quá 2 dòng: \"{t}\"")
    lines = ["# Kiểm final", "", "| Mục | Đo được |", "|---|---|"] + [f"| {k} | {v} |" for k, v in measured.items()]
    lines += ["", "## Cảnh báo", ""] + ([f"- {w}" for w in warns] or ["- Không có."])
    (r.ep.review / "final_check.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"ok": not warns, "warnings": warns, "measured": measured}
