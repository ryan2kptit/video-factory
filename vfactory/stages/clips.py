"""Clips stage: image-to-video per shot, clip QA by the vision plugin, one repair retry, reuse at another length.

- The job id is saved (<clip>.pending.json) before waiting, so an interrupted run resumes the same job.
- The budget guard books each clip's estimate before start() and releases it once the real cost is in the ledger.
- A clip of the same image + prompt made at another length is reused when the assembler can stretch it (slow
  down <= video.max_slowdown, then hold the last frame).
- "animate": "still" makes a free slow push-in with ffmpeg instead of calling the video plugin.
"""
from __future__ import annotations

import concurrent.futures as cf
import math
from pathlib import Path

from ..core.util import COLOR_TAGS, TO709, ffprobe_video, file_hash, read_json, run as sh_run, say, short_hash, write_json

CLIP_QA = (
    "These {n} images are frames, in order, from one short clip of a {style_desc}. The clip animates the first frame. "
    "Intended motion: \"{motion}\".\nLook for generation errors a viewer would notice:\n"
    "- floating_object: something hangs in the air unsupported, or a held object (paper, phone, bag, cup) leaves the hand and floats\n"
    "- hands: extra or missing fingers, merged or extra arms or hands\n"
    "- morph: a face or body changes identity, melts or warps\n"
    "- text: letters or numbers appear\n"
    "- talking: a character clearly talks or lip-syncs\n"
    "- unexpected_element: a person, hand, animal or object enters or appears that the intended motion does not ask for\n"
    "- unintended_motion: things move that should stay still (walls, doors, furniture drift or slide; camera moves when it should not)\n"
    "severity 0-10: 0 = clean, 5 = a viewer would notice, 8+ = must redo.\n"
    'Return JSON only: {{"ok": true, "severity": 0, "issues": [{{"type": "floating_object", "frame": 2, "desc": "short"}}], "notes": "short"}}'
)


def need_seconds(run, tl: dict) -> dict[str, float]:
    dur = {s["id"]: s["dur"] for s in tl["shots"]}
    need = dict(dur)
    for sh in run.ep.shots:  # a reused clip must also be long enough for the shot that reuses it
        if sh.get("reuse"):
            need[sh["reuse"]] = max(need.get(sh["reuse"], 0), dur[sh["id"]] + 1.0)
    return need


def still_clip(run, sh: dict, img: Path, secs: float) -> Path:
    fps = run.look.fps
    W, H = run.look.W, run.look.H
    d = run.ep.work / "clips"
    d.mkdir(parents=True, exist_ok=True)
    frames = int(round((secs + 0.5) * fps))
    out = d / f"{sh['id']}_still_{short_hash({'img': file_hash(img), 'f': frames, 'wh': [W, H, fps], 'col': 709})}.mp4"
    if not out.exists():
        say(f"  clip tĩnh {sh['id']} ({secs + 0.5:.1f}s, ffmpeg, miễn phí)")
        sh_run(["ffmpeg", "-y", "-loop", "1", "-i", str(img), "-vf",
                f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase:flags=lanczos,crop={W * 2}:{H * 2},"
                f"zoompan=z='min(zoom+0.0005,1.06)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={fps},"
                f"setsar=1,{TO709},format=yuv420p", "-frames:v", str(frames), "-an", "-c:v", "libx264", "-preset", "medium",
                "-crf", "17", *COLOR_TAGS, str(out)])
    return out


def clip_job(run, sh: dict, img: Path, need: float, repair: bool = False) -> dict:
    v = run.cfg["video"]
    vid = run.provider("video")
    lo, hi = vid.info.get("durations", [1, 15])
    d = run.ep.work / "clips"
    d.mkdir(parents=True, exist_ok=True)
    secs = int(min(hi, max(v.get("min_duration", 2), lo, math.ceil(need + 0.2))))
    extra = f" {v['repair_line']}" if repair else ""
    prompt = f"{sh['motion']}. Characters do not talk.{extra} {v['prompt_suffix']}"
    refs = []
    if v["mode"] == "i2v+ref":
        from .images import sheet_dir

        refs = [sheet_dir(run) / f"{c}.png" for c in sh.get("characters", [])][:3]
    base = {"img": file_hash(img), "p": prompt, "m": v["model"], "r": v["resolution"], "mode": v["mode"],
            "refs": [file_hash(r) for r in refs], "prov": vid.name}
    dest = d / f"{sh['id']}_{short_hash({**base, 's': secs})}.mp4"
    if not dest.exists() and v.get("reuse_existing", True):
        slack = float(v.get("reuse_shortfall_s", 1.5))
        for s2 in range(hi, 0, -1):
            p2 = d / f"{sh['id']}_{short_hash({**base, 's': s2})}.mp4"
            if s2 != secs and p2.exists() and s2 + slack >= need:
                dest = p2
                break
    return {"shot": sh, "img": img, "prompt": prompt, "secs": secs, "refs": refs, "dest": dest}


def one_clip(run, j: dict) -> Path:
    v = run.cfg["video"]
    vid = run.provider("video")
    dest = j["dest"]
    pend = dest.with_suffix(".pending.json")
    est = vid.estimate(seconds=j["secs"], model=v["model"])
    run.guard.check(f"video shot {j['shot']['id']}", est, reserve=True)
    try:
        if pend.exists():
            rid = read_json(pend)["job_id"]
        else:
            rid = vid.start(j["prompt"], image=j["img"], duration=j["secs"], resolution=v["resolution"],
                            aspect_ratio=run.cfg["image"]["aspect_ratio"], model=v["model"], reference_images=j["refs"] or None)
            write_json(pend, {"job_id": rid, "shot": j["shot"]["id"], "provider": vid.name})
        res = vid.wait(rid, tag=f"{run.ep.slug}:video:{j['shot']['id']}", model=v["model"])
        vid.download(res, dest)
        write_json(dest.with_suffix(".json"), {"job_id": rid, "provider": vid.name, "prompt": j["prompt"],
                                               "result": {k: val for k, val in res.items() if k != "raw"}})
        pend.unlink(missing_ok=True)
    finally:
        run.guard.release(est)
    return dest


def run_jobs(run, jobs: list[dict]) -> None:
    todo = [j for j in jobs if not j["dest"].exists()]
    if not todo:
        return
    v = run.cfg["video"]
    est = sum(run.provider("video").estimate(seconds=j["secs"], model=v["model"]) for j in todo)
    say(f"  video: {len(todo)} clip, {sum(j['secs'] for j in todo)} giây, khoảng ${est:.2f}")
    errors = []
    with cf.ThreadPoolExecutor(max_workers=int(v.get("parallel", 4))) as ex:
        futs = {ex.submit(one_clip, run, j): j["shot"]["id"] for j in todo}
        for f in cf.as_completed(futs):
            try:
                f.result()
                say(f"  clip {futs[f]} xong")
            except SystemExit as e:  # budget guard: stop everything, finished clips stay cached
                errors.append(f"shot {futs[f]}: {e}")
            except Exception as e:  # keep the others running
                errors.append(f"shot {futs[f]}: {e}")
    if errors:
        raise SystemExit("Một số clip lỗi (clip đã xong vẫn được lưu, chạy lại để thử tiếp):\n  " + "\n  ".join(errors))


def qa_clip(run, clip: Path, sh: dict) -> dict:
    qf = clip.with_suffix(".qa.json")
    if qf.exists():
        return read_json(qf)
    dur = ffprobe_video(clip)["duration"]
    fdir = clip.parent / "qa_frames"
    fdir.mkdir(exist_ok=True)
    frames = []
    for q in run.cfg["qa"]["clip_frames"]:
        fp = fdir / f"{clip.stem}_{int(q * 100):02d}.jpg"
        if not fp.exists():
            sh_run(["ffmpeg", "-y", "-ss", f"{dur * q:.2f}", "-i", str(clip), "-map", "0:v:0", "-frames:v", "1",
                    "-vf", "scale=540:-2", "-q:v", "3", str(fp)])
        frames.append(fp)
    prompt = CLIP_QA.format(n=len(frames), style_desc=run.cfg["qa"]["style_desc"], motion=sh["motion"])
    r = run.provider("vision").ask_json(prompt, frames, model=run.cfg["vision"]["model"], tag=f"{run.ep.slug}:clipqa:{sh['id']}")
    r.setdefault("ok", True)
    r.setdefault("severity", 0)
    r.setdefault("issues", [])
    r.pop("candidates", None)
    write_json(qf, r)
    return r


def qa_safe(run, clip: Path, sh: dict) -> dict:
    try:
        return qa_clip(run, clip, sh)
    except SystemExit:
        raise
    except Exception as e:  # a vision call that gives up marks the clip unchecked (not cached)
        say(f"  kiểm clip {sh['id']}: bỏ cuộc ({str(e)[:160]})")
        return {"ok": True, "severity": 0, "issues": [], "unchecked": True,
                "notes": "CHƯA KIỂM: gọi vision không được, chạy lại hoặc tự xem khung hình"}


def stage(run, chosen: dict[str, Path], tl: dict) -> dict[str, Path]:
    ep, v = run.ep, run.cfg["video"]
    need = need_seconds(run, tl)
    shots = ep.ai_shots(run.only)
    stills = {s["id"]: still_clip(run, s, chosen[s["id"]], need[s["id"]]) for s in shots if s.get("animate") == "still"}
    jobs = [clip_job(run, s, chosen[s["id"]], need[s["id"]]) for s in shots if s.get("animate") != "still"]
    run_jobs(run, jobs)
    result = {j["shot"]["id"]: j["dest"] for j in jobs}
    qa: dict[str, dict] = {}
    if v.get("qa", True) and result:
        with cf.ThreadPoolExecutor(max_workers=int(v.get("parallel", 4))) as ex:
            qa = dict(zip(result, ex.map(lambda sid: qa_safe(run, result[sid], ep.shot_by_id[sid]), result)))
        limit = int(v.get("qa_fail_severity", 5))
        retries = []
        if int(v.get("qa_retry", 1)) > 0:
            retries = [clip_job(run, ep.shot_by_id[sid], chosen[sid], need[sid], repair=True)
                       for sid, r in qa.items() if not r.get("ok", True) and r.get("severity", 0) >= limit]
        if retries:
            say(f"  QA báo {len(retries)} clip lỗi: {', '.join(j['shot']['id'] for j in retries)}; tạo lại một lần")
            run_jobs(run, retries)
            for j in retries:
                sid = j["shot"]["id"]
                r2 = qa_safe(run, j["dest"], j["shot"])
                if r2.get("severity", 0) < qa[sid].get("severity", 0):
                    result[sid], qa[sid] = j["dest"], {**r2, "repaired": True}
    for sid, p in stills.items():
        result[sid] = p
        qa[sid] = {"ok": True, "severity": 0, "issues": [], "notes": "ảnh tĩnh zoom chậm bằng ffmpeg, không dùng AI video"}
    result = {s["id"]: result[s["id"]] for s in shots if s["id"] in result}
    lines = ["# Kiểm clip", "", "| Shot | OK | Mức lỗi (0-10) | Ghi chú |", "|---|---|---|---|"]
    for sid in result:
        r = qa.get(sid, {"notes": "tắt QA"})
        notes = "; ".join(f"{i.get('type')}: {i.get('desc')}" for i in r.get("issues", [])) or r.get("notes", "")
        okc = "CHƯA KIỂM" if r.get("unchecked") else ("có" if r.get("ok", True) else "KHÔNG")
        lines.append(f"| {sid}{' (tạo lại)' if r.get('repaired') else ''} | {okc} | {r.get('severity', 0)} | {notes} |")
    (ep.review / "clips_qa.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    write_json(ep.work / "clips" / "chosen.json", {k: p.name for k, p in result.items()})
    limit = int(v.get("qa_fail_severity", 5))
    bad = [sid for sid in result if not qa.get(sid, {}).get("ok", True) and qa[sid].get("severity", 0) >= limit]
    if bad:
        say(f"  CẢNH BÁO: clip vẫn lỗi sau khi tạo lại: {', '.join(bad)} (xem review/clips_qa.md; sửa `motion` rồi chạy lại)")
    return result
