"""Voice stage: per segment, tts -> (convert) -> tempo, with per-character timings for captions; then the timeline.

Cache layout in work/voice/:
  <seg>_<key>.mp3/.json            the tts read (key = hash of text, provider, voice settings, take, context)
  <seg>_<key>_src.mp3/.json        same, when a convert step follows (kept so a failed conversion is never re-bought)
  <seg>_<key>_c<ckey>.mp3/.json    converted read (ckey = hash of the convert settings + render label)
  ..._t1.100.mp3                   after ffmpeg atempo (free to change)

Per-segment knobs (same meaning as in phong302-pipeline):
  "take": 2                   read this segment again (new tts key), others untouched
  "keep_audio": "<key>"       keep an existing read when only a neighbour's text changed (context-keyed providers)
  "convert_render": "r2"      convert the same source read again (alias: "sts_render"); episode-level too; null = first
  "convert": {"stability": 0.7}  convert this segment with other settings (alias: "sts")
"""
from __future__ import annotations

import re
from pathlib import Path

from ..core import timeline as tlmod
from ..core.util import atomic_write_bytes, ffprobe_duration, file_hash, read_json, run as sh, say, short_hash, write_json
from ..text import timing as tx

CONVERT_KEYS = ("stability", "similarity", "model")


def _render_label(ep, seg: dict) -> tuple[str | None, dict]:
    data = ep.data
    if "convert_render" in seg:
        rr = seg["convert_render"]
    elif "sts_render" in seg:
        rr = seg["sts_render"]
    else:
        rr = data.get("convert_render", data.get("sts_render"))
    over_src = seg.get("convert") or seg.get("sts") or {}
    over = {k: over_src[k] for k in CONVERT_KEYS if k in over_src}
    if over:
        h = "s" + short_hash(over)[:6]
        rr = f"{rr}-{h}" if rr else h
    if rr:
        rr = str(rr)
        if not re.fullmatch(r"[A-Za-z0-9-]+", rr) or rr == "src":
            raise SystemExit(f"convert_render '{rr}' ({seg['id']}): chỉ dùng chữ, số và '-', và không dùng 'src'.")
    return rr, over


def stage(run) -> dict:
    ep, cfg = run.ep, run.cfg["voice"]
    tts_conf = cfg["tts"]
    tts = run.provider("tts")
    lang = cfg.get("language", "vi")
    conv_conf = cfg.get("convert") or {}
    use_conv = bool(conv_conf.get("provider")) and not tts.info.get("final") and not run.draft_voice
    conv = run.provider("convert") if use_conv else None
    tempo = float(cfg.get("tempo") or 1.0)
    d = ep.work / "voice"
    d.mkdir(parents=True, exist_ok=True)
    segs = ep.segments
    tag_map = tts_conf.get("tag_map")
    settings = {k: v for k, v in tts_conf.items() if k not in ("provider", "tag_map", "_note")}
    out = {}
    for i, seg in enumerate(segs):
        text = tx.to_tts_text(seg["text"], tag_map)
        kd = {"t": text, "p": tts.name, "s": settings, "l": lang}
        context = None
        if tts.info.get("uses_context"):
            context = {"prev": tx.to_tts_text(segs[i - 1]["text"], tag_map) if i > 0 else None,
                       "next": tx.to_tts_text(segs[i + 1]["text"], tag_map) if i + 1 < len(segs) else None}
            kd["ctx"] = context
        if seg.get("take"):
            kd["take"] = seg["take"]
        if run.voice_replay:
            kd["replay"] = file_hash(run.voice_replay / f"{seg['id']}.mp3")
        key = short_hash(kd)
        if seg.get("keep_audio"):
            kk = str(seg["keep_audio"])
            names = [f"{seg['id']}_{kk}_src", f"{seg['id']}_{kk}"]
            hit = next((n for n in names if (d / f"{n}.mp3").exists() and (d / f"{n}.json").exists()
                        and read_json(d / f"{n}.json").get("text") == text), None)
            if hit:
                key = kk
            else:
                say(f"  CHÚ Ý: keep_audio {kk} của {seg['id']} không có hoặc lời đã khác; đọc lại đoạn này")
        base = f"{seg['id']}_{key}" + ("_src" if conv else "")
        src, src_meta = d / f"{base}.mp3", d / f"{base}.json"
        if not (src.exists() and src_meta.exists()):
            say(f"  tts {seg['id']} ({len(text)} ký tự, {tts.name})")
            r = tts.synthesize(text, seg_id=seg["id"], language=lang, voice=tts_conf.get("voice"),
                               speed=tts_conf.get("speed"), context=context, tag=f"{ep.slug}:tts:{seg['id']}")
            atomic_write_bytes(src, r["audio"])
            write_json(src_meta, {"text": r.get("text") or text, "chars": r["chars"], "times": r["times"],
                                  "provider": tts.name, "voice": tts_conf.get("voice"), "credits": r.get("credits")})
        mp3, meta = src, src_meta
        if conv:
            rr, over = _render_label(ep, seg)
            cset = {**{k: v for k, v in conv_conf.items() if k not in ("provider", "_note")}, **over}
            ck = short_hash({"src": key, "p": conv.name, "s": cset, "rr": rr})
            mp3, meta = d / f"{seg['id']}_{key}_c{ck}.mp3", d / f"{seg['id']}_{key}_c{ck}.json"
            if not (mp3.exists() and meta.exists()):
                say(f"  đổi giọng {seg['id']} ({conv.name})")
                c = conv.convert(src, settings=cset, tag=f"{ep.slug}:convert:{seg['id']}")
                atomic_write_bytes(mp3, c["audio"])
                sm = read_json(src_meta)
                k = ffprobe_duration(mp3) / max(1e-6, ffprobe_duration(src))  # conversion keeps timing; absorb drift
                write_json(meta, {"text": sm["text"], "chars": sm["chars"], "times": [(a * k, b * k) for a, b in sm["times"]],
                                  "provider": conv.name, "settings": cset, "render": rr, "source": src.name,
                                  "credits": c.get("credits")})
        m = read_json(meta)
        raw_mp3, raw_meta = mp3, meta
        ctimes = tx.char_times(m["text"], m["chars"], [tuple(t) for t in m["times"]], ffprobe_duration(mp3))
        if abs(tempo - 1.0) > 1e-3:
            t_mp3 = mp3.with_name(f"{mp3.stem}_t{tempo:.3f}.mp3")
            if not t_mp3.exists():
                sh(["ffmpeg", "-y", "-i", str(mp3), "-af", f"atempo={tempo:.4f}", "-ar", "44100", "-b:a", "192k", str(t_mp3)])
            mp3 = t_mp3
            ctimes = [(a / tempo, b / tempo) for a, b in ctimes]
        dur = ffprobe_duration(mp3)
        words = tx.word_timings(m["text"], ctimes)
        speech_end = max((w["end"] for w in words), default=dur)
        out[seg["id"]] = {"mp3": mp3, "dur": dur, "speech_end": min(dur, speech_end + 0.12), "text": m["text"],
                          "ctimes": ctimes, "words": words, "raw": raw_mp3, "raw_meta": raw_meta,
                          "src": src if conv else None, "src_meta": src_meta if conv else None}
    return out


def vo_check(run, tts: dict) -> list[dict]:
    """Only when a convert step ran (not mock / replay / draft). Writes review/vo_check.md. Never stops the run."""
    chk = run.cfg["voice"].get("check") or {}
    rows_in = [(sid, t) for sid, t in tts.items() if t.get("src") and t["src"].exists() and t["raw"] != t["src"]]
    if not rows_in or not chk.get("enabled", True) or run.mock:
        return []
    from ..qa import vo_check as vc

    stt = run.provider("stt")
    probe = vc.names_in([t["text"] for t in tts.values()]) | {w.lower() for w in chk.get("watch_words", [])}
    rows = []
    for sid, t in rows_in:
        try:
            rows.append(vc.check_segment(sid, t["src"], t["src_meta"], t["raw"], t["raw_meta"], stt,
                                         run.ep.work / "voice" / "stt", tag=f"{run.ep.slug}:qa:vo-check:{sid}",
                                         probe_words=probe, passes=int(chk.get("passes", 2)),
                                         language=run.cfg["voice"].get("language", "vi")))
        except (RuntimeError, ValueError) as e:
            rows.append({"segment": sid, "src": t["src"].name, "conv": t["raw"].name, "stt": None, "pitch": [],
                         "flags": [f"không kiểm được: {str(e)[:120]}"]})
    (run.ep.review / "vo_check.md").write_text(vc.report_md(rows, run.ep.slug), encoding="utf-8")
    flagged = [r for r in rows if r["flags"]]
    say(f"  kiểm giọng: {len(flagged)}/{len(rows)} đoạn cần nghe lại (review/vo_check.md)")
    return rows


def timeline(run, tts: dict) -> dict:
    v, look = run.cfg["voice"], run.cfg["look"]
    tl = tlmod.build(run.ep.shots, {k: t["speech_end"] for k, t in tts.items()}, fps=int(look["fps"]),
                     gap_s=float(v.get("gap_s", 0.3)), lead_in_s=float(v.get("lead_in_s", 0.2)),
                     twist_segment=run.ep.data.get("twist_segment"), twist_pause_s=float(look.get("twist_pause_s", 0.5)))
    write_json(run.ep.work / "timeline.json", tl)
    return tl
