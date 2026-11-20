"""Publish stage: package -> a person's consent -> post (now or at the scheduled time) -> status -> posts log.

Files (runs/<channel>/<slug>/out/publish/):
  package.json   what would be posted: video + sha256, caption, cover time, labels, interactions, schedule
  caption.txt, cover.jpg, checklist.md
  consent.json   written only by a person: the review page's "Duyệt & đăng" button or `vf publish approve`
  result.json    publish_id, status, post id, link
Channel log: runs/<channel>/posts.jsonl (posts.<provider>.jsonl for mock), one row per attempt; used to refuse
double posts of the same video to the same account and to keep the daily cap.

Rules enforced before anything is sent: consent exists for this exact file (sha256), final gate approved for this
file, privacy picked by the person and allowed by the account, AI label on when the pack requires it, branded
content never private, not posted before (unless --force), daily cap, scheduled time reached.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ..core.util import ffprobe_video, read_json, run as sh_run, say, sha256_file, write_json

DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
        "t2": 0, "t3": 1, "t4": 2, "t5": 3, "t6": 4, "t7": 5, "cn": 6}


class PublishRefused(SystemExit):
    pass


def pub_dir(ep) -> Path:
    return ep.out / "publish"


def posts_log(run) -> Path:
    prov = run.provider("publish").name
    return run.pack.runs_dir / ("posts.jsonl" if prov not in ("mock",) else f"posts.{prov}.jsonl")


def log_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def append_log(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def next_slot(schedule: dict, now: datetime | None = None) -> datetime | None:
    """Next posting time from the pack schedule ({"days": ["mon","wed","fri"], "time": "19:30", "tz": ...})."""
    days = [DAYS.get(str(d).lower(), d) for d in (schedule or {}).get("days") or []]
    if not days:
        return None
    tz = ZoneInfo(schedule.get("tz", "Asia/Ho_Chi_Minh"))
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    hh, mm = (int(x) for x in str(schedule.get("time", "19:30")).split(":"))
    for add in range(0, 8):
        d = (now + timedelta(days=add)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if d.weekday() in days and d > now + timedelta(minutes=5):
            return d
    return None


def build_caption(ep, pcfg: dict) -> tuple[str, list[str]]:
    epp = ep.data.get("publish") or {}
    warns = []
    cap = epp.get("caption")
    if isinstance(cap, list):
        cap = "\n".join(cap)
    if not cap:
        cap = ep.data.get("title", "")
        warns.append("tập chưa có caption riêng (publish.caption), đang dùng tên tập")
    tags = epp.get("hashtags", pcfg.get("hashtags") or [])
    hashtags = " ".join(t if t.startswith("#") else f"#{t}" for t in tags)
    text = pcfg.get("caption_template", "{caption}\n{hashtags}\n{disclaimer}").format(
        caption=cap, hashtags=hashtags, disclaimer=pcfg.get("disclaimer", ""), title=ep.data.get("title", ""),
        episode=ep.data.get("episode", ""))
    return "\n".join(l for l in text.splitlines() if l.strip()), warns


def prepare(run, final: Path, tl: dict | None = None) -> dict:
    ep, pcfg = run.ep, run.cfg["publish"]
    epp = ep.data.get("publish") or {}
    d = pub_dir(ep)
    d.mkdir(parents=True, exist_ok=True)
    caption, warns = build_caption(ep, pcfg)
    info = ffprobe_video(final)
    cover_at = float(epp.get("cover_at_s", pcfg.get("cover_at_s", 0.5)))
    cover_at = min(max(0.0, cover_at), max(0.0, info["duration"] - 0.1))
    sh_run(["ffmpeg", "-y", "-ss", f"{cover_at:.3f}", "-i", str(final), "-frames:v", "1", "-q:v", "2", str(d / "cover.jpg")])
    at = epp.get("at")
    if at:
        sched = datetime.fromisoformat(at)
        if sched.tzinfo is None:
            sched = sched.replace(tzinfo=ZoneInfo(pcfg["schedule"].get("tz", "Asia/Ho_Chi_Minh")))
    else:
        sched = next_slot(pcfg.get("schedule") or {})
    labels = {**pcfg.get("labels", {}), **(epp.get("labels") or {})}
    inter = {**pcfg.get("interactions", {}), **(epp.get("interactions") or {})}
    pkg = {"slug": ep.slug, "pack": ep.pack.name, "video": str(final), "video_sha256": sha256_file(final),
           "seconds": round(info["duration"], 2), "caption": caption, "cover_at_s": cover_at, "cover_ms": int(cover_at * 1000),
           "labels": labels, "interactions": inter, "scheduled_at": sched.isoformat() if sched else None,
           "provider": pcfg.get("provider"), "account": pcfg.get("account", "default"), "warnings": warns}
    write_json(d / "package.json", pkg)
    (d / "caption.txt").write_text(caption + "\n", encoding="utf-8")
    lines = [f"# Gói đăng {ep.slug}", "",
             f"- Video: `{run.rel(final)}` ({pkg['seconds']} giây), sha256 `{pkg['video_sha256'][:12]}…`",
             f"- Nơi đăng: {pkg['provider']} · tài khoản `{pkg['account']}`",
             f"- Giờ đăng: {pkg['scheduled_at'] or 'ngay khi bấm Duyệt & đăng'}",
             f"- Nhãn: AI-generated {'BẬT' if labels.get('aigc') else 'TẮT'} · Your brand {'BẬT' if labels.get('brand_organic') else 'tắt'}"
             f" · Branded content {'BẬT' if labels.get('brand_content') else 'tắt'} (không đổi được sau khi đăng)",
             f"- Tương tác: bình luận {'mở' if inter.get('comment') else 'tắt'}, duet {'mở' if inter.get('duet') else 'tắt'}, "
             f"stitch {'mở' if inter.get('stitch') else 'tắt'}",
             f"- Ảnh bìa: giây {cover_at:.1f} (`cover.jpg`)", "", "## Caption", "", "```", caption, "```", ""]
    items = list(pcfg.get("checklist") or [])
    if items:
        lines += ["## Checklist của kênh", ""] + [f"- [ ] {c}" for c in items] + [""]
    qa_notes = list(warns)
    for f, label in ((ep.review / "final_check.md", "kiểm final"), (ep.review / "vo_check.md", "kiểm giọng"),
                     (ep.review / "clips_qa.md", "kiểm clip")):
        if f.exists():
            qa_notes.append(f"xem {label}: `{run.rel(f)}`")
    lines += ["## Còn cần xem", ""] + [f"- {n}" for n in qa_notes]
    (d / "checklist.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return pkg


def _video(run) -> Path:
    f = run.ep.out / f"{run.ep.slug}.mp4"
    if not f.exists():
        raise PublishRefused(f"Chưa có video {run.rel(f)}. Chạy `vf run` trước.")
    return f


def consent(run, *, privacy: str, when: str = "scheduled", caption: str | None = None, interactions: dict | None = None,
            labels: dict | None = None, by: str = "cli", account: dict | None = None) -> dict:
    """A person agrees to post this exact file with these settings. Also approves the final gate for the file."""
    ep, pcfg = run.ep, run.cfg["publish"]
    final = _video(run)
    pkg_f = pub_dir(ep) / "package.json"
    pkg = read_json(pkg_f) if pkg_f.exists() else prepare(run, final)
    sha = sha256_file(final)
    if pkg["video_sha256"] != sha:
        pkg = prepare(run, final)
    if not privacy:
        raise PublishRefused("Chưa chọn quyền riêng tư. TikTok yêu cầu người đăng tự chọn, không có giá trị mặc định.")
    acc = account or run.provider("publish").account()
    if acc.get("privacy_options") and privacy not in acc["privacy_options"]:
        raise PublishRefused(f"Quyền riêng tư {privacy} không có trong danh sách tài khoản cho phép: {', '.join(acc['privacy_options'])}.")
    lab = {**pkg["labels"], **(labels or {})}
    if pcfg.get("labels", {}).get("require_aigc") and not lab.get("aigc"):
        raise PublishRefused("Pack bắt buộc bật nhãn AI-generated cho mọi bài. Không đăng khi nhãn này tắt.")
    if lab.get("brand_content") and privacy == "SELF_ONLY":
        raise PublishRefused("Bài có nhãn Branded content không được để riêng tư (luật TikTok).")
    if when == "now":
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    elif when == "scheduled":
        at = pkg.get("scheduled_at") or datetime.now(timezone.utc).isoformat(timespec="seconds")
    else:
        dt = datetime.fromisoformat(when)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(pcfg["schedule"].get("tz", "Asia/Ho_Chi_Minh")))
        at = dt.isoformat()
    rec = {"video_sha256": sha, "privacy": privacy, "caption": caption if caption is not None else pkg["caption"],
           "labels": lab, "interactions": {**pkg["interactions"], **(interactions or {})}, "cover_ms": pkg["cover_ms"],
           "at": at, "consented_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "by": by,
           "account": {k: acc.get(k) for k in ("nickname", "username")}, "provider": run.provider("publish").name}
    for k, disabled in (("comment", "comment_disabled"), ("duet", "duet_disabled"), ("stitch", "stitch_disabled")):
        if acc.get(disabled):
            rec["interactions"][k] = False
    write_json(pub_dir(ep) / "consent.json", rec)
    run.gates.approve("final", sha, by=by)
    (ep.out / f"{ep.slug}.APPROVED").write_text(f"approved {sha}\n")
    return rec


def _already_posted(rows: list[dict], sha: str, account: str) -> dict | None:
    last = {}
    for r in rows:
        if r.get("sha256") == sha and r.get("account") == account:
            last = r
    return last if last and last.get("status") != "FAILED" else None


def post(run, *, dry_run: bool = False, force: bool = False, ignore_schedule: bool = False, wait_s: float = 600) -> dict:
    ep, pcfg = run.ep, run.cfg["publish"]
    final = _video(run)
    d = pub_dir(ep)
    cf = d / "consent.json"
    if not cf.exists():
        raise PublishRefused("Chưa có sự đồng ý đăng cho tập này. Mở `vf review` và bấm \"Duyệt & đăng\", "
                             "hoặc chạy `vf publish approve`.")
    con = read_json(cf)
    sha = sha256_file(final)
    if con["video_sha256"] != sha:
        raise PublishRefused("Video đã đổi sau khi bạn đồng ý đăng (sha256 khác). Xem lại và duyệt lại.")
    if run.gates.status("final", sha) != "approved":
        raise PublishRefused("Cổng final chưa duyệt cho đúng file video này.")
    if pcfg.get("labels", {}).get("require_aigc") and not con["labels"].get("aigc"):
        raise PublishRefused("Nhãn AI-generated đang tắt mà pack bắt buộc bật.")
    if not con.get("privacy"):
        raise PublishRefused("Chưa chọn quyền riêng tư.")
    now = datetime.now(timezone.utc)
    at = datetime.fromisoformat(con["at"])
    if at > now and not ignore_schedule:
        raise PublishRefused(f"Chưa tới giờ đăng ({at.isoformat()}). Job nền `vf publish run-due` sẽ đăng đúng giờ.")
    account_name = pcfg.get("account", "default")
    log = posts_log(run)
    rows = log_rows(log)
    prev = _already_posted(rows, sha, account_name)
    if prev and not force:
        raise PublishRefused(f"Video này đã đăng (hoặc đang đăng) lên tài khoản `{account_name}` lúc {prev.get('ts')} "
                             f"({prev.get('status')} {prev.get('url', '')}). Không đăng trùng; dùng --force nếu thật sự muốn.")
    day_ago = now - timedelta(hours=24)
    recent = [r for r in rows if r.get("account") == account_name and r.get("status") != "FAILED"
              and datetime.fromisoformat(r["ts"]) > day_ago]
    cap = int(pcfg.get("max_posts_per_day", 3))
    if len(recent) >= cap and not force:
        raise PublishRefused(f"Đã đăng {len(recent)} bài trong 24 giờ qua, chạm giới hạn {cap} bài/ngày của pack.")
    prov = run.provider("publish")
    acc = prov.account()
    if not acc.get("can_post", True):
        raise PublishRefused(f"TikTok báo tài khoản chưa đăng được lúc này: {acc.get('reason', '')}. Thử lại sau.")
    if acc.get("privacy_options") and con["privacy"] not in acc["privacy_options"]:
        raise PublishRefused(f"Quyền riêng tư {con['privacy']} không còn hợp lệ cho tài khoản ({', '.join(acc['privacy_options'])}).")
    secs = ffprobe_video(final)["duration"]
    if acc.get("max_duration_s") and secs > float(acc["max_duration_s"]):
        raise PublishRefused(f"Video dài {secs:.0f} giây, tài khoản chỉ cho tối đa {acc['max_duration_s']} giây.")
    args = dict(caption=con["caption"], privacy=con["privacy"], cover_ms=con.get("cover_ms", 0), labels=con["labels"],
                interactions=con["interactions"])
    if dry_run:
        write_json(d / "dry_run.json", {"provider": prov.name, "account": acc, "video": str(final), "bytes": final.stat().st_size, **args})
        say(f"  (dry-run) sẽ đăng {final.name} lên {prov.name} `{acc.get('nickname')}` với {con['privacy']}; không gửi gì. "
            f"Chi tiết: {run.rel(d / 'dry_run.json')}")
        return {"status": "DRY_RUN"}
    base_row = {"slug": ep.slug, "sha256": sha, "account": account_name, "provider": prov.name, "privacy": con["privacy"],
                "labels": con["labels"]}
    append_log(log, {"ts": now.isoformat(timespec="seconds"), **base_row, "status": "STARTED"})
    try:
        r = prov.post(final, tag=f"{ep.slug}:publish", **args)
    except BaseException as e:
        append_log(log, {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **base_row, "status": "FAILED",
                         "error": str(e)[:500]})
        write_json(d / "result.json", {"status": "FAILED", "error": str(e)[:1000]})
        raise
    pid = r["publish_id"]
    res = {"publish_id": pid, "status": "PROCESSING", "provider": prov.name, "account": acc.get("nickname")}
    write_json(d / "result.json", res)
    res = refresh_status(run, res, acc, wait_s=wait_s)
    append_log(log, {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **base_row, "publish_id": pid,
                     "status": res["status"], "post_ids": res.get("post_ids", []), "url": res.get("url", "")})
    return res


def refresh_status(run, res: dict, acc: dict | None = None, wait_s: float = 600, every: float = 10) -> dict:
    prov = run.provider("publish")
    t_end = time.monotonic() + wait_s
    while True:
        st = prov.status(res["publish_id"])
        res.update({"status": st["status"], "fail_reason": st.get("fail_reason"), "post_ids": st.get("post_ids", [])})
        if st["post_ids"]:
            res["url"] = prov.post_url(acc or {}, st["post_ids"][0])
        if st["status"] in ("PUBLISH_COMPLETE", "FAILED", "SEND_TO_USER_INBOX") or time.monotonic() > t_end:
            break
        time.sleep(every)
    write_json(pub_dir(run.ep) / "result.json", res)
    if res["status"] == "PUBLISH_COMPLETE" and not res.get("post_ids"):
        say("  TikTok đã nhận bài; link bài có sau khi TikTok duyệt xong (thường khoảng 1 phút, có khi vài giờ). "
            "Chạy `vf publish status` để lấy link.")
    return res


def due(packs: list) -> list[Path]:
    """Episode spec paths whose consent time has come and that have no result yet."""
    from ..core.config import Pack

    out = []
    now = datetime.now(timezone.utc)
    for pack in packs:
        pack = pack if isinstance(pack, Pack) else Pack.by_name(pack)
        for cf in sorted(pack.runs_dir.glob("*/out/publish/consent.json")):
            slug = cf.parents[2].name
            if slug.endswith("__mock") or (cf.parent / "result.json").exists():
                continue
            if datetime.fromisoformat(read_json(cf)["at"]) <= now:
                spec = pack.episodes_dir / f"{slug}.json"
                if spec.exists():
                    out.append(spec)
    return out
