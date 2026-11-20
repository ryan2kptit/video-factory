"""Gate 1: validate the spec, lint it, write review/script.md with the cost estimate. Nothing is paid here."""
from __future__ import annotations

from pathlib import Path

from ..core.config import validate
from ..core.util import say
from ..text.timing import to_tts_text


def estimate(run) -> dict:
    """USD (and ElevenLabs credits) the remaining paid steps would cost, from the providers' own price tables."""
    ep, cfg = run.ep, run.cfg
    vcfg = cfg["voice"]
    tts = run.provider("tts")
    texts = [to_tts_text(s["text"], vcfg["tts"].get("tag_map")) for s in ep.segments]
    chars = sum(len(t) for t in texts)
    est_vo_s = chars / 15.5 / float(vcfg.get("tempo") or 1.0)
    n_ai = len(ep.ai_shots())
    n_still = len([s for s in ep.ai_shots() if s.get("animate") == "still"])
    img, vid, vis = run.provider("image"), run.provider("video"), run.provider("vision")
    n = int(cfg["image"]["candidates"])
    with_refs = len([s for s in ep.ai_shots() if s.get("characters") or s.get("extra_refs")])
    out = {
        "tts": sum(tts.estimate(text=t) for t in texts),
        "images": img.estimate(n=n * with_refs, model=cfg["image"]["model"], edit=True)
                  + img.estimate(n=n * (n_ai - with_refs), model=cfg["image"]["model"]),
        "vision": (n_ai + (n_ai - n_still)) * vis.estimate(),
        "video": vid.estimate(seconds=est_vo_s * (n_ai - n_still) / max(1, n_ai) + (n_ai - n_still) * 0.8,
                              model=cfg["video"]["model"]),
    }
    credits = 0
    conv = (vcfg.get("convert") or {})
    if conv.get("provider") and not tts.info.get("final"):
        credits = int(est_vo_s / 60 * 1000 * float(vcfg.get("tempo") or 1.0))
    return {"usd": {k: round(v, 2) for k, v in out.items()}, "total_usd": round(sum(out.values()), 2), "credits": credits,
            "vo_seconds": round(est_vo_s, 1), "chars": chars}


def stage(run) -> dict:
    ep = run.ep
    errors, warns = validate(ep)
    est = estimate(run)
    d = ep.data
    title = f"{d.get('series') or ep.cfg['channel'].get('series', '')} · Tập {d.get('episode', '?')}: {d.get('title', '')}"
    v = ep.cfg["voice"]
    lines = [f"# {title}", "",
             f"Lời: {est['chars']} ký tự, khoảng {est['vo_seconds']:.0f} giây. Giọng: {v['tts'].get('provider')}:{v['tts'].get('voice')}"
             + (f" → {v['convert'].get('provider')}:{v['convert'].get('voice_name') or v['convert'].get('voice_id')}" if (v.get('convert') or {}).get('provider') else "")
             + f", tempo {v.get('tempo', 1.0)}.", "", "## Lời đọc", ""]
    for s in ep.segments:
        tw = "  ← lặng trước câu này (cú lật)" if s["id"] == d.get("twist_segment") else ""
        lines.append(f"- **{s['id']}** {s['text']}{tw}")
    lines += ["", "## Shot", "", "| Shot | Lời | Nhân vật | Hình | Chuyển động | Chữ trên hình |", "|---|---|---|---|---|---|"]
    for sh in ep.shots:
        onscreen = " / ".join(filter(None, [sh.get("tag", "")] + [t["text"] for t in sh.get("tags", [])]
                                     + [p["text"] for p in sh.get("popups", [])]))
        segs = ", ".join(sh.get("segments", [])) or "—"
        if sh.get("type") == "card":
            lines.append(f"| {sh['id']} | — | — | thẻ {sh['card']} ({sh.get('duration')}s) | — | {sh.get('card_title', '')} |")
        elif sh.get("reuse"):
            lines.append(f"| {sh['id']} | {segs} | — | dùng lại clip shot {sh['reuse']} | — | {onscreen} |")
        elif sh.get("source_clip"):
            lines.append(f"| {sh['id']} | {segs} | — | clip có sẵn `{Path(sh['source_clip']).name}` | — | {onscreen} |")
        elif sh.get("montage"):
            parts = " / ".join(Path(m["source_clip"]).name for m in sh["montage"])
            lines.append(f"| {sh['id']} | {segs} | — | montage: {parts} | — | {' · '.join(m.get('tag', '') for m in sh['montage'])} |")
        else:
            mot = "ảnh tĩnh zoom chậm (miễn phí)" if sh.get("animate") == "still" else sh.get("motion", "")
            lines.append(f"| {sh['id']} | {segs} | {', '.join(sh.get('characters', []))} | {sh.get('image_prompt', '')} | {mot} | {onscreen} |")
    if errors:
        lines += ["", "## LỖI (phải sửa trước khi chạy)", ""] + [f"- {e}" for e in errors]
    if warns:
        lines += ["", "## Cảnh báo", ""] + [f"- {w}" for w in warns]
    lines += ["", "## Chi phí ước tính (USD)", ""] + [f"- {k}: ${val:.2f}" for k, val in est["usd"].items()]
    lines.append(f"- **Tổng: ${est['total_usd']:.2f}**" + (f" + khoảng {est['credits']} credit ElevenLabs" if est["credits"] else "")
                 + " (chưa gồm character sheet làm một lần)")
    b = ep.cfg.get("budget") or {}
    if b.get("max_usd") is not None:
        lines.append(f"- Trần ngân sách của tập: ${b['max_usd']:.2f} (vượt trần thì factory dừng trước khi gọi API).")
    lines += ["", "Duyệt cổng này nghĩa là đồng ý mức chi phí ước tính ở trên."]
    p = ep.review / "script.md"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for w in warns:
        say(f"  cảnh báo: {w}")
    if errors:
        raise SystemExit("File tập có lỗi:\n  " + "\n  ".join(errors) + f"\n(chi tiết: {run.rel(p)})")
    run.check_gate("script", run.script_hash(),
                   f"Đọc {run.rel(p)} (lời, bảng shot, cảnh báo, chi phí ước tính ${est['total_usd']:.2f}). Chưa tốn tiền.")
    return est
