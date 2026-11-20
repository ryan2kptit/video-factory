"""Narrator check when the voice chain has a `convert` step: source read vs the same read after conversion.

Ported from phong302-pipeline/p302/vocheck.py (2026-11-18). A voice changer sometimes changes a Vietnamese tone
the source read got right (Phòng 302 Ep5 v08 "chuyển" -> "chuyện"; Ep4 v03 "Minh" fell like "mình"). Two checks
per segment, both on the raw files (before tempo):
1. STT diff: the `stt` plugin hears both files `passes` times; a word the conversion is heard saying differently
   from the source (and the source never did) is flagged. Cached by audio hash.
2. Pitch probe on level-tone words STT cannot separate: capitalised level-tone words (names) + check.watch_words.
   A level tone should stay flat; falling clearly more than the source sounds like the falling (huyền) tone.
Advice for the person approving the final gate, never a block.
"""
from __future__ import annotations

import difflib
import re
import subprocess
import unicodedata
from collections import Counter
from pathlib import Path

import numpy as np

from ..core.util import ffprobe_duration, file_hash, read_json, write_json
from ..text import timing as tx

TONES = {"̀", "́", "̃", "̉", "̣"}  # huyền, sắc, ngã, hỏi, nặng
SR = 16000
FALL_EXTRA_ST = 1.2
FALL_MIN_ST = 1.0
SENT_END = re.compile(r"[.!?…:][\"”»)]*$")


def toks(s: str) -> list[str]:
    s = unicodedata.normalize("NFC", tx.strip_tags(s)).lower()
    return [w for w in (re.sub(r"[^\w]", "", w) for w in s.split()) if w]


def untone(w: str) -> str:
    return unicodedata.normalize("NFC", "".join(c for c in unicodedata.normalize("NFD", w) if c not in TONES))


def is_level(w: str) -> bool:
    return not any(c in TONES for c in unicodedata.normalize("NFD", w))


def word_diff(ref: list[str], got: list[str]) -> list[dict]:
    out = []
    sm = difflib.SequenceMatcher(a=ref, b=got, autojunk=False)
    for op, a0, a1, b0, b1 in sm.get_opcodes():
        if op == "equal":
            continue
        r, g = ref[a0:a1], got[b0:b1]
        if op == "replace" and len(r) == len(g):
            for x, y in zip(r, g):
                out.append({"src": x, "conv": y, "kind": "tone" if untone(x) == untone(y) else "word"})
        else:
            out.append({"src": " ".join(r), "conv": " ".join(g), "kind": "word"})
    return out


def stt_cached(stt, audio: Path, cache_dir: Path, tag: str, pass_no: int, language: str) -> str:
    cache_dir.mkdir(parents=True, exist_ok=True)
    cf = cache_dir / f"{Path(audio).stem}.{file_hash(audio)[:10]}.p{pass_no}.json"
    if cf.exists():
        return read_json(cf).get("text", "")
    r = stt.transcribe(audio, language=language, tag=tag)
    write_json(cf, {"file": Path(audio).name, "text": r.get("text", "")})
    return r.get("text", "")


def decode(audio: Path) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(audio), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                         check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def f0_track(x: np.ndarray, t0: float, t1: float, fmin: float = 60, fmax: float = 260) -> np.ndarray:
    n, hop = int(0.04 * SR), int(0.01 * SR)
    a, b = max(0, int(t0 * SR)), min(len(x), int(t1 * SR))
    if b - a < n:
        return np.array([])
    floor = 0.03 * float(np.percentile(np.abs(x), 99) or 1e-6)
    lo, hi = int(SR / fmax), int(SR / fmin)
    win = np.hanning(n)
    out = []
    for i in range(a, b - n, hop):
        fr = x[i:i + n] * win
        if np.sqrt(np.mean(fr ** 2)) < floor:
            continue
        ac = np.fft.irfft(np.abs(np.fft.rfft(fr, 2 * n)) ** 2)[:n]
        if ac[0] <= 0:
            continue
        ac = ac / ac[0]
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[k] < 0.4:
            continue
        if 1 <= k < n - 1:
            y0, y1, y2 = ac[k - 1], ac[k], ac[k + 1]
            d = 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2 + 1e-12)
            k = k + float(np.clip(d, -0.5, 0.5))
        out.append(SR / k)
    f = np.array(out)
    if len(f) >= 3:
        med = np.median(f)
        f = f[(f > med * 0.7) & (f < med * 1.4)]
    return f


def fall_st(f: np.ndarray) -> float | None:
    if len(f) < 5:
        return None
    k = max(2, len(f) // 3)
    return float(12 * np.log2(np.median(f[:k]) / np.median(f[-k:])))


def names_in(texts: list[str]) -> set[str]:
    out = set()
    for text in texts:
        prev = None
        for w, _, _ in tx.spoken_words(text):
            n = unicodedata.normalize("NFC", w)
            clean = re.sub(r"[^\w]", "", n)
            starts = prev is None or bool(SENT_END.search(prev)) or n[:1] in "\"“«("
            if clean and clean[0].isupper() and not starts and is_level(clean):
                out.add(clean.lower())
            prev = n
    return out


def watch_idx(text: str, words: set[str]) -> list[int]:
    idx = []
    for i, (w, _, _) in enumerate(tx.spoken_words(text)):
        clean = re.sub(r"[^\w]", "", unicodedata.normalize("NFC", w)).lower()
        if clean and clean in words:
            idx.append(i)
    return idx


def word_spans(meta: dict, audio_dur: float) -> list[dict]:
    ctimes = tx.char_times(meta["text"], meta["chars"], [tuple(t) for t in meta["times"]], audio_dur)
    return tx.word_timings(meta["text"], ctimes)


def check_segment(sid: str, src: Path, src_meta: Path, conv: Path, conv_meta: Path, stt, cache_dir: Path, tag: str,
                  probe_words: set[str] | None = None, passes: int = 2, language: str = "vi") -> dict:
    sm, cm = read_json(src_meta), read_json(conv_meta)
    row: dict = {"segment": sid, "src": Path(src).name, "conv": Path(conv).name, "stt": None, "pitch": [], "flags": []}
    if stt is not None:
        ref = toks(sm["text"])
        s_txts = [stt_cached(stt, src, cache_dir, f"{tag}:src", p, language) for p in range(passes)]
        c_txts = [stt_cached(stt, conv, cache_dir, f"{tag}:conv", p, language) for p in range(passes)]
        src_off: Counter = Counter()
        for t in s_txts:
            src_off |= Counter((d["src"], d["conv"], d["kind"]) for d in word_diff(ref, toks(t)))
        added: Counter = Counter()
        for t in c_txts:
            c = Counter((d["src"], d["conv"], d["kind"]) for d in word_diff(ref, toks(t)))
            for pair, _n in (c - src_off).items():
                added[pair] += 1
        new = [{"want": w, "heard": h, "kind": k, "passes": n} for (w, h, k), n in added.items()]
        row["stt"] = {"src_all": s_txts, "conv_all": c_txts, "added": new,
                      "src_off_script": [(w, h) for (w, h, _k) in src_off]}
        for d in new:
            row["flags"].append(f"STT: '{d['want']}' nghe thành '{d['heard']}'"
                                + (" (sai dấu" if d["kind"] == "tone" else " (khác chữ, có thể STT nghe nhầm")
                                + f", {d['passes']}/{passes} lần nghe)")
    xs, xc = decode(src), decode(conv)
    ws, wc = word_spans(sm, ffprobe_duration(src)), word_spans(cm, ffprobe_duration(conv))
    for i in watch_idx(sm["text"], probe_words if probe_words is not None else names_in([sm["text"]])):
        if i >= len(ws) or i >= len(wc):
            continue
        fs = fall_st(f0_track(xs, ws[i]["start"], ws[i]["end"]))
        fc = fall_st(f0_track(xc, wc[i]["start"], wc[i]["end"]))
        p = {"word": ws[i]["w"], "start": round(ws[i]["start"], 2), "src_fall_st": None if fs is None else round(fs, 2),
             "conv_fall_st": None if fc is None else round(fc, 2)}
        if fs is not None and fc is not None and fc - fs >= FALL_EXTRA_ST and fc >= FALL_MIN_ST:
            p["flag"] = True
            row["flags"].append(f"cao độ: '{p['word']}' ở {p['start']:.1f}s rơi {fc:.1f} nửa cung (bản gốc {fs:.1f}), "
                                f"nghe như dấu huyền")
        row["pitch"].append(p)
    return row


def report_md(rows: list[dict], slug: str) -> str:
    flagged = [r for r in rows if r["flags"]]
    lines = [f"# Kiểm giọng đọc {slug}: bản gốc so với bản đã đổi giọng", "",
             f"{len(flagged)}/{len(rows)} đoạn có chỗ cần nghe lại. Đây là gợi ý để nghe, không chặn cổng final.", "",
             "Sửa một đoạn mà không đọc lại: đặt `\"convert_render\": \"r2\"` (chữ mới bất kỳ) trên đoạn đó để đổi giọng lại; "
             "hoặc `\"convert\": {\"stability\": 0.7}` để đổi với thông số khác; hoặc `\"take\": 2` để đọc lại từ đầu. "
             "(Tên cũ `sts_render` / `sts` vẫn dùng được.)", ""]
    if flagged:
        lines += ["| Đoạn | Cần nghe |", "|---|---|"] + [f"| {r['segment']} | {'; '.join(r['flags'])} |" for r in flagged] + [""]
    lines += ["## Chi tiết", ""]
    for r in rows:
        lines.append(f"- **{r['segment']}** `{r['conv']}`")
        if r.get("stt"):
            lines += [f"  - STT gốc (lần {k + 1}): {t}" for k, t in enumerate(r["stt"]["src_all"])]
            lines += [f"  - STT đã đổi (lần {k + 1}): {t}" for k, t in enumerate(r["stt"]["conv_all"])]
            if r["stt"].get("src_off_script"):
                lines.append("  - Bản gốc cũng nghe khác kịch bản (không do đổi giọng): "
                             + ", ".join(f"{a} → {b}" for a, b in r["stt"]["src_off_script"]))
        for p in r["pitch"]:
            lines.append(f"  - {p['word']} ({p['start']}s): rơi {p['src_fall_st']} → {p['conv_fall_st']} nửa cung"
                         + (" **← nghe lại**" if p.get("flag") else ""))
    return "\n".join(lines) + "\n"
