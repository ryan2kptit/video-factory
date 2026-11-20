"""Bring assets over from phong302-pipeline, and compare a factory run with the live pipeline's output.

Everything here only READS the old folder (shutil.copy2 copies; nothing is written, moved or run there).

What can be copied (vf import-legacy --what ...):
  fonts      bible/fonts/*                     -> packs/<p>/fonts/
  sheets     bible/nhan-vat/<KEY>.png/.json    -> packs/<p>/characters/   (approved character sheets)
  episodes   episodes/tap-NN.json              -> packs/<p>/episodes/     (never overwrites)
  clips      clips the episodes reuse          -> runs/<p>/<slug>/work/clips/ (where 'episodes/<slug>/work/...' resolves)
  fixtures   approved voice lines + timeline   -> tests/fixtures/legacy/<slug>/{voice,expected}/
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from .core.config import Pack
from .core.util import FACTORY_ROOT, deep_merge, read_json, say, short_hash, write_json
from .text.timing import to_tts_text

EP_RE = re.compile(r"^tap-\d+\.json$")
FIXTURES = FACTORY_ROOT / "tests" / "fixtures" / "legacy"


def _copy(src: Path, dst: Path, overwrite: bool = False) -> bool:
    if dst.exists() and not overwrite:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return True


def legacy_voice_file(src_root: Path, ep: dict, slug: str, seg_index: int) -> tuple[Path, Path]:
    """The narrator file phong302-pipeline used for one segment (same key logic as its make_episode.stage_tts)."""
    bible = read_json(src_root / "bible" / "bible.json")
    voice = dict(bible["voice"])
    for k, v in (ep.get("voice") or {}).items():
        voice[k] = {**voice.get(k, {}), **v} if isinstance(v, dict) else v
    prov = voice["provider"]
    pc = voice.get(prov, {})
    segs = ep["segments"]
    seg = segs[seg_index]
    tt = lambda s: to_tts_text(s["text"], pc.get("tag_map", {}))  # noqa: E731
    text = tt(seg)
    if prov == "elevenlabs":
        ctx = pc.get("context", True)
        kd = {"t": text, "p": prov, "v": pc["voice_name"], "m": pc["model"], "st": pc["stability"], "si": pc["similarity"],
              "l": voice["language"], "prev": tt(segs[seg_index - 1]) if seg_index > 0 and ctx else None,
              "next": tt(segs[seg_index + 1]) if seg_index + 1 < len(segs) and ctx else None}
        if seg.get("take"):
            kd["take"] = seg["take"]
    elif prov == "sts":
        kd = {"t": text, "p": prov, "sv": pc["source_voice"], "ss": pc.get("source_speed"), "l": voice["language"],
              "v": pc["voice_name"], "m": pc["model"], "st": pc["stability"], "si": pc["similarity"]}
        if seg.get("take"):
            kd["take"] = seg["take"]
    else:
        kd = {"t": text, "v": pc.get("voice_id"), "s": pc.get("speed"), "l": voice["language"], "r": pc.get("replace"), "p": prov}
    key = seg.get("keep_audio") or short_hash(kd)
    d = src_root / "episodes" / slug / "work" / "tts"
    name = f"{seg['id']}_{key}"
    if prov == "sts":
        rr = seg["sts_render"] if "sts_render" in seg else ep.get("sts_render")
        over = {k: seg["sts"][k] for k in ("stability", "similarity", "model") if k in (seg.get("sts") or {})}
        if over:
            h = "s" + short_hash(over)[:6]
            rr = f"{rr}-{h}" if rr else h
        if rr:
            name += f"_{rr}"
    return d / f"{name}.mp3", d / f"{name}.json"


def import_legacy(src_root: Path, pack: Pack, what: set[str], slugs: list[str] | None = None, overwrite: bool = False) -> dict:
    src_root = Path(src_root).expanduser().resolve()
    if not (src_root / "bible" / "bible.json").exists():
        raise SystemExit(f"{src_root} không giống thư mục phong302-pipeline (thiếu bible/bible.json).")
    rep: dict[str, list] = {k: [] for k in ("fonts", "sheets", "episodes", "clips", "fixtures", "skipped", "missing")}
    if "fonts" in what:
        for f in sorted((src_root / "bible" / "fonts").glob("*")):
            (rep["fonts"] if _copy(f, pack.fonts_dir / f.name, overwrite) else rep["skipped"]).append(f.name)
    if "sheets" in what:
        for f in sorted((src_root / "bible" / "nhan-vat").glob("*.png")):
            for g in (f, f.with_suffix(".json")):
                if g.exists():
                    (rep["sheets"] if _copy(g, pack.characters_dir / g.name, overwrite) else rep["skipped"]).append(g.name)
    eps = sorted(p for p in (src_root / "episodes").glob("tap-*.json") if EP_RE.match(p.name))
    if slugs:
        eps = [p for p in eps if p.stem in slugs]
    if "episodes" in what:
        for p in eps:
            (rep["episodes"] if _copy(p, pack.episodes_dir / p.name, False) else rep["skipped"]).append(p.name)
    if "clips" in what:
        for p in eps:
            spec = read_json(p)
            refs = []
            for sh in spec["shots"]:
                if sh.get("source_clip"):
                    refs.append(sh["source_clip"])
                refs += [m["source_clip"] for m in sh.get("montage", [])]
            for r in sorted(set(refs)):
                src = src_root / r
                if not src.exists():
                    rep["missing"].append(r)
                    continue
                (rep["clips"] if _copy(src, pack.resolve(r), overwrite) else rep["skipped"]).append(r)
    if "fixtures" in what:
        for p in eps:
            spec, slug = read_json(p), p.stem
            out = FIXTURES / slug
            ok = True
            for i, seg in enumerate(spec["segments"]):
                mp3, meta = legacy_voice_file(src_root, spec, slug, i)
                if not (mp3.exists() and meta.exists()):
                    rep["missing"].append(f"{slug}/{mp3.name}")
                    ok = False
                    continue
                _copy(mp3, out / "voice" / f"{seg['id']}.mp3", True)
                m = read_json(meta)
                write_json(out / "voice" / f"{seg['id']}.json", {"text": m["text"], "chars": m["chars"], "times": m["times"],
                                                                 "legacy_file": mp3.name})
            for f, name in ((src_root / "episodes" / slug / "work" / "timeline.json", "timeline.json"),
                            (src_root / "episodes" / slug / "work" / "overlay_events.json", "overlay_events.json"),
                            (src_root / "episodes" / slug / "out" / f"{slug}.report.json", "report.json")):
                if f.exists():
                    _copy(f, out / "expected" / name, True)
                else:
                    rep["missing"].append(f"{slug}/{name}")
            if ok:
                rep["fixtures"].append(slug)
    return rep


def compare(expected_dir: Path, run_dir: Path, tol: float = 1e-3) -> dict:
    """Factory run vs live pipeline: shot frames, segment starts, mute windows, overlay events (kind, text, times)."""
    exp_tl = read_json(Path(expected_dir) / "timeline.json")
    got_tl = read_json(Path(run_dir) / "work" / "timeline.json")
    diffs = []
    if len(exp_tl["shots"]) != len(got_tl["shots"]):
        diffs.append(f"số shot {len(got_tl['shots'])} ≠ {len(exp_tl['shots'])}")
    for a, b in zip(exp_tl["shots"], got_tl["shots"]):
        if a["id"] != b["id"] or a["frames"] != b["frames"]:
            diffs.append(f"shot {a['id']}: {b['frames']} khung ≠ {a['frames']}")
    for a, b in zip(exp_tl["segments"], got_tl["segments"]):
        if a["id"] != b["id"] or abs(a["start"] - b["start"]) > tol or abs(a["dur"] - b["dur"]) > tol:
            diffs.append(f"đoạn {a['id']}: bắt đầu {b['start']:.4f} ≠ {a['start']:.4f} / dài {b['dur']:.4f} ≠ {a['dur']:.4f}")
    if len(exp_tl["mute"]) != len(got_tl["mute"]) or any(abs(x - y) > tol for p, q in zip(exp_tl["mute"], got_tl["mute"]) for x, y in zip(p, q)):
        diffs.append(f"khoảng lặng {got_tl['mute']} ≠ {exp_tl['mute']}")
    if abs(exp_tl["total"] - got_tl["total"]) > tol:
        diffs.append(f"tổng {got_tl['total']:.3f}s ≠ {exp_tl['total']:.3f}s")
    ev_diffs = 0
    ef = Path(expected_dir) / "overlay_events.json"
    if ef.exists():
        exp_ev = read_json(ef)
        got_ev = read_json(Path(run_dir) / "work" / "overlay_events.json")
        if len(exp_ev) != len(got_ev):
            diffs.append(f"số chữ trên hình {len(got_ev)} ≠ {len(exp_ev)}")
        for a, b in zip(exp_ev, got_ev):
            same = (a["kind"] == b["kind"] and a["text"] == b["text"] and abs(a["start"] - b["start"]) <= tol
                    and abs(a["end"] - b["end"]) <= tol and a.get("color") == b.get("color") and a.get("slot") == b.get("slot"))
            if not same:
                ev_diffs += 1
                if ev_diffs <= 5:
                    diffs.append(f"chữ trên hình: {b['kind']} \"{b['text']}\" {b['start']:.3f}-{b['end']:.3f} ≠ "
                                 f"{a['kind']} \"{a['text']}\" {a['start']:.3f}-{a['end']:.3f}")
    return {"ok": not diffs, "diffs": diffs, "shots": len(got_tl["shots"]), "total_s": round(got_tl["total"], 3),
            "expected_total_s": round(exp_tl["total"], 3), "events": len(read_json(ef)) if ef.exists() else None}
