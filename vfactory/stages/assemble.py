"""Assembly: one normalized segment per shot -> concat -> Pillow overlay track -> audio mix -> mux.

Ported from phong302-pipeline make_episode.stage_assemble/events/render_overlay/render_audio (2026-11-18).
Output: out/<slug>.mp4 (W x H, fps from the pack, H.264 high, AAC 192k 48 kHz, -16 LUFS voice),
review/final_frames.jpg, work/overlay_events.json, out/<slug>.report.json.
"""
from __future__ import annotations

from pathlib import Path

from ..core.util import (COLOR_TAGS, TO709, ffprobe_video, file_hash, need_ffmpeg, read_json, run as sh_run, say,
                         short_hash, write_json)
from ..render import cards, overlays as ov
from ..text import timing as tx


def _placeholder(run, src: Path, seconds: float = 8.0) -> Path:
    """Mock runs only: a stand-in for a library clip that is not in this factory yet."""
    out = run.ep.work / "placeholders" / f"{src.stem}.mp4"
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        sh_run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=0xB4C8FF:s=720x1280:d={seconds}:r=24", "-vf", f"{TO709},format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", *COLOR_TAGS, str(out)])
    return out


def source(run, p: str) -> Path:
    f = run.pack.resolve(p)
    if f.exists():
        return f
    if run.mock:
        say(f"  (mock) chưa có clip nguồn {p}: dùng khung giả")
        return _placeholder(run, f)
    raise SystemExit(f"Không thấy clip nguồn {p} (tìm ở {f}). Chép clip vào library/ của pack hoặc chạy `vf import-legacy`.")


def clip_segment(run, a: Path, name: str, clip: Path, frames: int, offset: float) -> Path:
    """Normalize part of a clip to W x H @ fps for `frames` frames: slow down <= max_slowdown, then hold the last frame."""
    fps, W, H = run.look.fps, run.look.W, run.look.H
    dur = frames / fps
    cdur = ffprobe_video(clip)["duration"]
    offset = min(max(0.0, offset), max(0.0, cdur - 0.5))
    avail = cdur - offset
    slow = min(float(run.cfg["video"].get("max_slowdown", 1.15)), dur / avail) if dur > avail else 1.0
    pad = max(0.0, dur - avail * slow) + 0.2
    key = short_hash({"clip": file_hash(clip), "f": frames, "o": round(offset, 3), "slow": round(slow, 3), "wh": [W, H, fps], "col": 709})
    out = a / f"seg_{name}_{key}.mp4"
    if not out.exists():
        sh_run(["ffmpeg", "-y", "-ss", f"{offset:.3f}", "-i", str(clip), "-map", "0:v:0", "-vf",
                f"setpts={slow:.4f}*PTS,scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},"
                f"fps={fps},setsar=1,tpad=stop_mode=clone:stop_duration={pad:.3f},format=yuv420p",
                "-frames:v", str(frames), "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "17", *COLOR_TAGS, str(out)])
    return out


def events(run, tts: dict, tl: dict) -> list[dict]:
    ep = run.ep
    cap = run.cfg["captions"]
    ev = []
    seg_start = {s["id"]: s["start"] for s in tl["segments"]}
    tl_shots = {s["id"]: s for s in tl["shots"]}
    header = ep.header
    for sh in ep.shots:
        s = tl_shots[sh["id"]]
        st, en = s["start"], s["start"] + s["dur"]
        if sh.get("type") == "card":
            continue
        if header:
            ev.append({"kind": "header", "text": header, "start": st, "end": en})
        for sid in sh["segments"]:
            a = tts[sid]
            phrases = tx.caption_phrases(a["text"], a["words"], ep.caption_replace, max_chars=int(cap["max_chars"]),
                                         max_words=int(cap["max_words"]), soft_min=int(cap.get("soft_break_min", 12)))
            base = seg_start[sid]
            for i, p in enumerate(phrases):
                nxt = phrases[i + 1]["start"] + base if i + 1 < len(phrases) else base + a["speech_end"] + 0.25
                ev.append({"kind": "caption", "text": p["text"], "start": base + p["start"], "end": min(en, nxt)})

        def at_time(needle, sh=sh, st=st):
            if needle:
                for sid in sh["segments"]:
                    t = tx.find_time(tts[sid]["text"], tts[sid]["ctimes"], needle)
                    if t is not None:
                        return seg_start[sid] + t
            return st + 0.15

        if sh.get("tag"):
            ev.append({"kind": "tag", "text": sh["tag"], "start": at_time(sh.get("tag_at")), "end": en})
        if sh.get("tags"):
            starts = [at_time(t.get("at")) for t in sh["tags"]]
            for i, t in enumerate(sh["tags"]):
                ev.append({"kind": "tag", "text": t["text"], "start": starts[i], "end": starts[i + 1] if i + 1 < len(starts) else en})
        if sh.get("montage"):
            n = len(sh["montage"])
            for i, m in enumerate(sh["montage"]):
                if m.get("tag"):
                    ev.append({"kind": "tag", "text": m["tag"], "start": st + (en - st) * i / n, "end": st + (en - st) * (i + 1) / n})
        for p in sh.get("popups", []):
            ev.append({"kind": "popup", "text": p["text"], "color": p.get("color", "violet"), "slot": p.get("slot", 0),
                       "bubble": p.get("bubble", False), "start": at_time(p.get("at")), "end": en})
    return ev


def render_overlay(run, tts: dict, tl: dict, a: Path) -> Path:
    look = run.look
    ev = events(run, tts, tl)
    write_json(run.ep.work / "overlay_events.json", ev)
    key = short_hash({"ev": ev, "look": run.cfg["look"], "fonts": str(look.fonts_dir), "v": 1})
    out = a / f"overlay_{key}.mov"
    if out.exists():
        return out
    frames_dir = a / f"ovl_{key}"
    frames_dir.mkdir(exist_ok=True)
    anim = [(0.0, 0.55), (0.05, 0.9), (0.10, 1.12), (0.16, 1.0)]  # pop-up scale keyframes
    cuts = {0.0, tl["total"]}
    for e in ev:
        cuts.add(round(e["start"], 3))
        cuts.add(round(e["end"], 3))
        if e["kind"] == "popup":
            for dt, _ in anim:
                cuts.add(round(e["start"] + dt, 3))
    cuts = sorted(c for c in cuts if 0 <= c <= tl["total"])
    cache: dict[str, str] = {}
    entries = []
    for i in range(len(cuts) - 1):
        t0, t1 = cuts[i], cuts[i + 1]
        if t1 - t0 < 1e-3:
            continue
        mid = (t0 + t1) / 2
        layers, sig = [], []
        for kind in ("header", "tag", "popup", "caption"):
            for e in ev:
                if e["kind"] != kind or not (e["start"] <= mid < e["end"]):
                    continue
                if kind == "popup":
                    scale = 1.0
                    for dt, sc in anim:
                        if mid >= e["start"] + dt:
                            scale = sc
                    sig.append((kind, e["text"], e["slot"], scale))
                    layers.append(("popup", e, scale))
                else:
                    sig.append((kind, e["text"]))
                    layers.append((kind, e, 1.0))
        sk = short_hash(sig)
        if sk not in cache:
            drawn = []
            for kind, e, scale in layers:
                if kind == "header":
                    drawn.append(ov.header(look, e["text"]))
                elif kind == "tag":
                    drawn.append(ov.tag(look, e["text"]))
                elif kind == "popup":
                    drawn.append(ov.popup(look, e["text"], e["color"], e["slot"], scale, e.get("bubble", False)))
                else:
                    drawn.append(ov.caption(look, e["text"]))
            png = frames_dir / f"{sk}.png"
            ov.compose(look, drawn).save(png)
            cache[sk] = png.name
        entries.append((cache[sk], t1 - t0))
    lst = frames_dir / "list.ffconcat"
    body = ["ffconcat version 1.0"]
    for name, dur in entries:
        body += [f"file '{name}'", f"duration {dur:.4f}"]
    body.append(f"file '{entries[-1][0]}'")
    lst.write_text("\n".join(body) + "\n")
    sh_run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-vf", f"fps={look.fps},format=argb",
            "-c:v", "qtrle", "-t", f"{tl['total']:.3f}", str(out)])
    return out


def render_audio(run, tts: dict, tl: dict, a: Path) -> Path:
    T = tl["total"]
    lk = run.cfg["look"]
    music = run.ep.data.get("music") or lk.get("music")
    music_path = run.pack.resolve(music) if music else None
    lufs = float(lk.get("loudness_lufs", -16))
    ding = a / "ding.wav"
    if lk.get("sfx_ding") and not ding.exists():
        sh_run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=f=1568:d=0.4", "-f", "lavfi", "-i", "sine=f=2093:d=0.4",
                "-filter_complex", "[0][1]amix=inputs=2:normalize=0,afade=t=out:st=0.03:d=0.37,volume=0.35", "-ar", "48000", str(ding)])
    inputs, filters, labels = [], [], []
    for i, s in enumerate(tl["segments"]):
        inputs += ["-i", str(tts[s["id"]]["mp3"])]
        filters.append(f"[{i}:a]aresample=48000,atrim=0:{s['dur'] + 0.15:.3f},adelay={int(round(s['start'] * 1000))}:all=1[v{i}]")
        labels.append(f"[v{i}]")
    n = len(labels)
    filters.append(f"{''.join(labels)}amix=inputs={n}:normalize=0:dropout_transition=0,apad=whole_dur={T:.3f},atrim=0:{T:.3f},"
                   f"loudnorm=I={lufs:.0f}:TP=-1.5:LRA=11,aresample=48000[vo]")
    mix_in, idx = ["[vo]"], n
    if lk.get("sfx_ding") and ding.exists():
        ev = read_json(run.ep.work / "overlay_events.json") if (run.ep.work / "overlay_events.json").exists() else []
        pops = sorted({round(e["start"], 3) for e in ev if e["kind"] == "popup"})
        card_starts = [s["start"] for s in tl["shots"] if run.ep.shot_by_id[s["id"]].get("type") == "card"]
        times = sorted(set(pops) | {round(t + 0.1, 3) for t in card_starts})
        if times:
            inputs += ["-i", str(ding)]
            filters.append(f"[{idx}:a]asplit={len(times)}" + "".join(f"[ds{k}]" for k in range(len(times))))
            for k, t in enumerate(times):
                filters.append(f"[ds{k}]adelay={int(t * 1000)}:all=1[d{k}]")
            filters.append("".join(f"[d{k}]" for k in range(len(times))) +
                           f"amix=inputs={len(times)}:normalize=0,apad=whole_dur={T:.3f},atrim=0:{T:.3f}[sfx]")
            mix_in.append("[sfx]")
            idx += 1
    if music_path and music_path.exists():
        below = float(lk.get("music_db_below_voice", 20))
        inputs += ["-stream_loop", "-1", "-i", str(music_path)]
        mutes = "".join(f",volume=enable='between(t,{m0:.3f},{m1:.3f})':volume=0" for m0, m1 in tl["mute"])
        filters.append(f"[{idx}:a]aresample=48000,atrim=0:{T:.3f},loudnorm=I={lufs - below:.0f}:TP=-20{mutes},"
                       f"afade=t=in:d=0.6,afade=t=out:st={max(0, T - 1.5):.3f}:d=1.5[mus]")
        mix_in.append("[mus]")
    filters.append(f"{''.join(mix_in)}amix=inputs={len(mix_in)}:normalize=0,alimiter=limit=0.95,atrim=0:{T:.3f}[out]")
    out = a / "mix.wav"
    sh_run(["ffmpeg", "-y", *inputs, "-filter_complex", ";".join(filters), "-map", "[out]", "-ar", "48000", "-ac", "2", str(out)])
    return out


def review_frames(run, final: Path, tl: dict) -> None:
    d = run.ep.review / "frames"
    d.mkdir(exist_ok=True)
    items = []
    for s in tl["shots"]:
        t = s["start"] + s["dur"] * 0.6
        p = d / f"shot_{s['id']}.jpg"
        sh_run(["ffmpeg", "-y", "-ss", f"{t:.3f}", "-i", str(final), "-frames:v", "1", "-q:v", "3", str(p)])
        items.append((p, f"shot {s['id']} · {s['start']:.1f}s"))
    ov.contact_sheet(items, run.look.fonts_dir / run.cfg["look"]["fonts"]["small"], cols=6, thumb_h=420,
                     out=run.ep.review / "final_frames.jpg")


def stage(run, tts: dict, tl: dict, clips: dict[str, Path]) -> Path:
    need_ffmpeg()
    ep, look = run.ep, run.look
    fps, W, H = look.fps, look.W, look.H
    a = ep.work / "assemble"
    a.mkdir(parents=True, exist_ok=True)
    seg_files = []
    tl_shots = {s["id"]: s for s in tl["shots"]}
    for sh in ep.shots:
        s = tl_shots[sh["id"]]
        frames, dur = s["frames"], s["dur"]
        if sh.get("type") == "card":
            png = a / f"card_{sh['id']}.png"
            cards.render(look, sh, run.cfg["cards"]).save(png)
            out = a / f"seg_{sh['id']}_{short_hash({'png': file_hash(png), 'f': frames, 'wh': [W, H, fps], 'col': 709})}.mp4"
            if not out.exists():
                sh_run(["ffmpeg", "-y", "-loop", "1", "-i", str(png), "-vf",
                        f"zoompan=z='min(zoom+0.0007,1.05)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={fps},"
                        f"setsar=1,{TO709},format=yuv420p", "-frames:v", str(frames), "-an", "-c:v", "libx264", "-preset", "medium",
                        "-crf", "17", *COLOR_TAGS, str(out)])
        elif sh.get("montage"):
            n = len(sh["montage"])
            parts, used = [], 0
            for i, m in enumerate(sh["montage"]):
                pf = frames // n if i < n - 1 else frames - used
                used += pf
                parts.append(clip_segment(run, a, f"{sh['id']}m{i}", source(run, m["source_clip"]), pf, float(m.get("clip_from", 0.3))))
            out = a / f"seg_{sh['id']}_{short_hash({'parts': [p.name for p in parts]})}.mp4"
            if not out.exists():
                lst = a / f"montage_{sh['id']}.txt"
                lst.write_text("".join(f"file '{p.name}'\n" for p in parts))
                sh_run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)])
        elif sh.get("source_clip"):
            clip = source(run, sh["source_clip"])
            cdur = ffprobe_video(clip)["duration"]
            cfrom = sh.get("clip_from", 0)
            off = max(0.0, cdur - dur - 0.1) if cfrom == "end" else float(cfrom)
            out = clip_segment(run, a, sh["id"], clip, frames, off)
        else:
            src_id = sh.get("reuse", sh["id"])
            clip = clips[src_id]
            cdur = ffprobe_video(clip)["duration"]
            offset = max(0.0, cdur - dur - 0.1) if sh.get("reuse") else 0.0
            out = clip_segment(run, a, sh["id"], clip, frames, offset)
        seg_files.append(out)
    concat = a / "concat.txt"
    concat.write_text("".join(f"file '{p.name}'\n" for p in seg_files))
    base = a / "base.mp4"
    sh_run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", str(base)])
    overlay = render_overlay(run, tts, tl, a)
    mix = render_audio(run, tts, tl, a)
    final = ep.out / f"{ep.slug}.mp4"
    sh_run(["ffmpeg", "-y", "-i", str(base), "-i", str(overlay), "-i", str(mix), "-filter_complex",
            # overlay in RGB: decode the base as BT.709, composite, encode back with the BT.709 matrix
            "[0:v]scale=in_color_matrix=bt709:in_range=tv,format=gbrp[b];[1:v]format=gbrap[o];"
            f"[b][o]overlay=0:0:eof_action=pass:format=gbrp,{TO709},format=yuv420p[v]",
            "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-profile:v", "high",
            "-r", str(fps), *COLOR_TAGS, "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-t", f"{tl['total']:.3f}",
            "-movflags", "+faststart", str(final)])
    review_frames(run, final, tl)
    return final


def report(run, final: Path, tl: dict, final_check: dict) -> dict:
    info = ffprobe_video(final)
    v = run.cfg["voice"]
    rep = {"video": run.rel(final), "width": info.get("width"), "height": info.get("height"), "fps": info.get("r_frame_rate"),
           "seconds": round(info["duration"], 2), "shots": len(tl["shots"]),
           "voice": f"{run.provider('tts').name}:{v['tts'].get('voice')}"
                    + (f" -> {v['convert'].get('provider')}:{v['convert'].get('voice_name')}" if (v.get('convert') or {}).get('provider') and not run.mock else ""),
           "video_model": f"{run.provider('video').name}:{run.cfg['video']['model']}", "cost": run.ledger.summary(),
           "final_check": final_check, "mock": run.mock}
    write_json(run.ep.out / f"{run.ep.slug}.report.json", rep)
    say(f"  -> {run.rel(final)}  {info.get('width')}x{info.get('height')} {info.get('r_frame_rate')} {info['duration']:.1f}s")
    say(f"  chi phí tới giờ: {run.ledger.summary()}")
    return rep
