"""Images stage: character sheets (once per pack), N candidates per shot with references, vision scoring, gate.

Prompts for the scorer use the pack's qa.style_desc / qa.style_check, weights from qa.image_weights.
Per-shot knobs: characters, extra_refs ["shot:03"], image_variant (re-roll), image_fix (one edit on the pick);
packs/<channel>/... overrides.json in the run folder: {"picks": {"07": 1}} picks candidate c1 for shot 07.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image

from ..core.util import atomic_write_bytes, file_hash, read_json, say, short_hash, write_json
from ..render.overlays import contact_sheet
from ..text import timing as tx

SHOT_SCORE = (
    "You check frames for a {style_desc}. The first {n_refs} image(s) are references ({ref_names}), in this order. "
    "The last {n_cands} image(s) are candidates for one shot, numbered from 0.\nCharacters: {desc}\nShot: {shot}\n"
    "Score each candidate 0-10: face (faces/markings match the references), outfit (clothes and colors match), "
    "style ({style_check}, same look as references), scene (matches the shot). "
    "stray_text = true if any letters, words, numbers, logos or watermarks are visible anywhere. "
    "full_bleed = false if the scene does not fill the whole frame (a framed picture, border or empty margin around it).\n"
    'Return JSON only: {{"candidates":[{{"index":0,"face":0,"outfit":0,"style":0,"scene":0,"stray_text":false,"full_bleed":true,"notes":"short"}}]}}'
)
SHEET_SCORE = (
    "These images are candidate character reference sheets for a {style_desc}.\nCharacter description: {desc}\n"
    "Style: {style}\nScore each image 0-10 on: match (matches the description; an animal described as a real four-legged "
    "animal with no clothes scores 0 if it wears clothes or stands upright like a person), consistency (same character, "
    "same outfit and colors in every view), style ({style_check}), usable (clear views, plain background, good as a "
    "reference). Set stray_text true if any letters, words, numbers or labels are visible.\n"
    'Return JSON only: {{"candidates":[{{"index":0,"match":0,"consistency":0,"style":0,"usable":0,"stray_text":false,"notes":"short"}}]}}'
)


def sheet_dir(run) -> Path:
    return run.pack.runs_dir / "_mock_characters" if run.mock else run.pack.characters_dir


def make_sheet(run, key: str) -> Path:
    """N sheet candidates, scored, best copied to packs/<channel>/characters/<KEY>.png (once per pack)."""
    cfg = run.cfg
    ch = cfg["characters"]
    dest = sheet_dir(run) / f"{key}.png"
    if dest.exists():
        return dest
    d = dest.parent / "candidates"
    d.mkdir(parents=True, exist_ok=True)
    toks = run.ep.tokens()
    tmpl = (ch.get("sheet_prompt_overrides") or {}).get(key) or ch["sheet_prompt"].replace("{KEY}", key)
    prompt = tx.expand_prompt(tmpl, toks)
    n = int(ch.get("sheet_candidates", 2))
    img = run.provider("image")
    model = cfg["image"]["model"]
    h = short_hash({"p": prompt, "n": n, "m": model, "ar": ch.get("sheet_aspect_ratio", "16:9"), "prov": img.name})
    cands = [d / f"{key}_{h}_c{i}.png" for i in range(n)]
    if not all(c.exists() for c in cands):
        say(f"  character sheet {key}: {n} ứng viên")
        for i, b in enumerate(img.generate(prompt, n=n, aspect_ratio=ch.get("sheet_aspect_ratio", "16:9"), model=model,
                                           resolution=ch.get("sheet_resolution", "1k"), tag=f"sheet:{key}")[:n]):
            atomic_write_bytes(cands[i], b)
        cands = [c for c in cands if c.exists()]
    sf = d / f"{key}_{h}.scores.json"
    if not sf.exists():
        q = cfg["qa"]
        r = run.provider("vision").ask_json(SHEET_SCORE.format(style_desc=q["style_desc"], style_check=q["style_check"],
                                                               desc=toks.get(key, key), style=toks.get("STYLE", "")),
                                            cands, model=cfg["vision"]["model"], tag=f"sheet-score:{key}")
        w = q["sheet_weights"]
        cs = r.get("candidates", [])
        for c in cs:
            c["total"] = round(sum(c.get(k, 0) * w[k] for k in ("match", "consistency", "style", "usable"))
                               + (w["stray_text"] if c.get("stray_text") else 0), 1)
        write_json(sf, {"candidates": cs, "best": max(range(len(cs)), key=lambda i: cs[i]["total"]) if cs else 0})
    sc = read_json(sf)
    shutil.copyfile(cands[min(sc["best"], len(cands) - 1)], dest)
    write_json(dest.with_suffix(".json"), {"source": cands[min(sc["best"], len(cands) - 1)].name, "scores": sc})
    return dest


def score(run, shot: dict, refs: list[Path], cands: list[Path]) -> dict:
    cfg = run.cfg
    q = cfg["qa"]
    toks = run.ep.tokens()
    chars = shot.get("characters", [])
    desc = "; ".join(f"{c}: {toks[c]}" for c in chars) or "no characters; refs show the room to keep"
    prompt = SHOT_SCORE.format(style_desc=q["style_desc"], style_check=q["style_check"], n_refs=len(refs),
                               ref_names=", ".join(chars) if chars else "scene reference", n_cands=len(cands), desc=desc,
                               shot=tx.expand_prompt(shot["image_prompt"], toks))
    r = run.provider("vision").ask_json(prompt, list(refs) + list(cands), model=cfg["vision"]["model"],
                                        tag=f"{run.ep.slug}:score:{shot['id']}")
    w = q["image_weights"]
    W, H = cfg["look"]["width"], cfg["look"]["height"]
    cs = r.get("candidates", [])
    for i, c in enumerate(cs):
        if i < len(cands):
            iw, ih = Image.open(cands[i]).size
            c["ratio_ok"] = abs(iw / ih - W / H) < 0.02
            c["size"] = f"{iw}x{ih}"
        c["total"] = round(sum(c.get(k, 0) * w[k] for k in ("face", "outfit", "style", "scene"))
                           + (w["stray_text"] if c.get("stray_text") else 0)
                           + (w["not_full_bleed"] if c.get("full_bleed") is False else 0)
                           + (w["bad_ratio"] if not c.get("ratio_ok", True) else 0), 1)
    return {"candidates": cs, "best": max(range(len(cs)), key=lambda i: cs[i]["total"]) if cs else 0}


def chosen_image(run, shot_id: str) -> Path | None:
    f = run.ep.work / "images" / f"{shot_id}.choice.json"
    if f.exists():
        return run.ep.work / "images" / read_json(f)["chosen"]
    return None


def stage(run) -> dict[str, Path]:
    ep, cfg = run.ep, run.cfg
    icfg = cfg["image"]
    shots = ep.ai_shots(run.only)
    img = run.provider("image")
    max_refs = int(img.info.get("max_refs", 5))
    ref_token = img.info.get("ref_token", "<IMAGE_{i}>")
    sheets = {k: make_sheet(run, k) for k in sorted({c for s in shots for c in s.get("characters", [])})}
    overrides = read_json(ep.dir / "overrides.json") if (ep.dir / "overrides.json").exists() else {}
    d = ep.work / "images"
    d.mkdir(parents=True, exist_ok=True)
    toks = ep.tokens()
    chosen: dict[str, Path] = {}
    review = []
    for sh in shots:
        refs, ref_index = [], {}
        for c in sh.get("characters", []):
            ref_index[c] = len(refs)
            refs.append(sheets[c])
        for r in sh.get("extra_refs", []):
            if r.startswith("shot:"):
                src = r.split(":", 1)[1]
                prev = chosen.get(src) or chosen_image(run, src)
                if prev:
                    refs.append(prev)
        refs = refs[:max_refs]
        prompt = tx.expand_prompt(sh["image_prompt"], toks, ref_index if refs else None, ref_token=ref_token)
        if refs and not sh.get("characters"):
            prompt += f" Keep the same room, props and colors as in {ref_token.format(i=0)}."
        n = int(icfg["candidates"])
        kd = {"p": prompt, "refs": [file_hash(r) for r in refs], "m": icfg["model"], "n": n, "res": icfg["resolution"],
              "ar": icfg["aspect_ratio"], "prov": img.name}
        if sh.get("image_variant"):
            kd["variant"] = sh["image_variant"]
        key = short_hash(kd)
        cands = [d / f"{sh['id']}_{key}_c{i}.png" for i in range(n)]
        if not all(c.exists() for c in cands):
            say(f"  ảnh shot {sh['id']}: {n} ứng viên, {len(refs)} tham chiếu")
            kw = dict(n=n, aspect_ratio=icfg["aspect_ratio"], model=icfg["model"], resolution=icfg["resolution"],
                      tag=f"{ep.slug}:img:{sh['id']}")
            imgs = img.edit(prompt, refs, **kw) if refs else img.generate(prompt, **kw)
            for i, b in enumerate(imgs[:n]):
                atomic_write_bytes(cands[i], b)
            cands = [c for c in cands if c.exists()]
        sf = d / f"{sh['id']}_{key}.scores.json"
        if not sf.exists():
            write_json(sf, score(run, sh, refs, cands))
        scores = read_json(sf)
        pick = int(overrides.get("picks", {}).get(sh["id"], scores["best"]))
        pick = min(pick, len(cands) - 1)
        chosen[sh["id"]] = cands[pick]
        if sh.get("image_fix"):
            fixed = d / f"{sh['id']}_{key}_c{pick}_fix_{short_hash(sh['image_fix'])}.png"
            if not fixed.exists():
                say(f"  sửa ảnh shot {sh['id']}: {sh['image_fix'][:60]}")
                outb = img.edit(sh["image_fix"], [cands[pick]], n=1, aspect_ratio=icfg["aspect_ratio"], model=icfg["model"],
                                resolution=icfg["resolution"], tag=f"{ep.slug}:imgfix:{sh['id']}")
                atomic_write_bytes(fixed, outb[0])
            chosen[sh["id"]] = fixed
            review.append((fixed, f"[CHỌN, đã sửa] shot {sh['id']} · {sh['image_fix'][:50]}"))
        write_json(d / f"{sh['id']}.choice.json", {"key": key, "chosen": chosen[sh["id"]].name, "pick": pick, "scores": scores})
        for i, c in enumerate(cands):
            s = scores["candidates"][i] if i < len(scores["candidates"]) else {}
            review.append((c, f"{'[CHỌN] ' if i == pick else ''}shot {sh['id']} c{i} · {s.get('total', '?')} · {str(s.get('notes', ''))[:60]}"))
    if review:
        contact_sheet(review, run.look.fonts_dir / cfg["look"]["fonts"]["small"], cols=4, thumb_h=480,
                      out=ep.review / "images.jpg")
    h = short_hash({k: v.name for k, v in chosen.items()})
    run.check_gate("images", h, f"Xem {run.rel(ep.review / 'images.jpg')} ([CHỌN] = ảnh tự chọn). Muốn chọn ảnh khác: "
                                f"tạo {run.rel(ep.dir / 'overrides.json')} dạng {{\"picks\": {{\"07\": 1}}}} rồi chạy lại.")
    return chosen
