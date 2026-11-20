"""vf: the video factory command line.

    vf run <episode.json> [--approve script|images|final] [--mock] [--voice-replay DIR] [--draft-voice] [--yes]
    vf status <episode.json>             gates, cost, publish state
    vf validate <episode.json>           free checks (works on *.draft.json too)
    vf review <episode.json>             "Duyệt & đăng" page on 127.0.0.1
    vf publish login <pack>              TikTok login once (OAuth in the browser)
    vf publish approve <episode.json> --privacy SELF_ONLY [--when now|scheduled|2026-11-23T19:30]
    vf publish post <episode.json> [--dry-run] [--force]
    vf publish status <episode.json>     refresh the post status / link
    vf publish run-due [--pack NAME]     post everything whose time has come (run by launchd every 10 min)
    vf publish scheduler                 write the launchd file for run-due (you load it yourself)
    vf sheets <pack> [--mock]            character sheets for every token character
    vf draft <pack> --slug tap-06 --brief "..." [--mock]
    vf new-pack <name>                   copy packs/_template
    vf providers                         list plugins and what they can do
    vf cost <pack>                       spend per episode
    vf import-legacy --from ~/Documents/phong302-pipeline --pack phong302 --what fonts,sheets,episodes,clips,fixtures
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .core.config import Episode, Pack, packs_root, validate
from .core.util import FACTORY_ROOT, read_json, say


def _run(ep_path: str, mock: bool = False, **kw):
    from .core.runner import Run

    return Run(Episode(Path(ep_path), mock=mock), **kw)


def cmd_run(a) -> int:
    from .core.runner import GateStop
    from .core.util import sha256_file

    run = _run(a.episode, mock=a.mock, yes=a.yes, voice_replay=a.voice_replay, draft_voice=a.draft_voice,
               only=set(a.only.split(",")) if a.only else None, max_usd=a.max_usd,
               publish_provider=a.publish_provider)
    if a.approve:
        h = None
        if a.approve == "script":
            h = run.script_hash()
        elif a.approve == "images":
            from .core.util import short_hash

            names = {}
            for sh in run.ep.ai_shots():
                f = run.ep.work / "images" / f"{sh['id']}.choice.json"
                if f.exists():
                    names[sh["id"]] = read_json(f)["chosen"]
            h = short_hash(names) if names else None
        elif a.approve == "final":
            mp4 = run.ep.out / f"{run.ep.slug}.mp4"
            if not mp4.exists():
                raise SystemExit("Chưa có video để duyệt final.")
            h = sha256_file(mp4)
        run.gates.approve(a.approve, h)
        say(f"đã duyệt cổng '{a.approve}'")
    try:
        run.run()
    except GateStop as g:
        say(g.message)
    return 0


def cmd_status(a) -> int:
    from .core.runner import Run
    from .core.util import sha256_file

    ep = Episode(Path(a.episode))
    run = Run(ep)
    mp4 = ep.out / f"{ep.slug}.mp4"
    hashes = {"script": run.script_hash(), "final": sha256_file(mp4) if mp4.exists() else None}
    for g in run.gates.names:
        say(f"cổng {g}: {run.gates.status(g, hashes.get(g))}")
    say("chi phí: " + json.dumps(run.ledger.summary(), ensure_ascii=False))
    pd = ep.out / "publish"
    for name in ("consent.json", "result.json"):
        if (pd / name).exists():
            d = read_json(pd / name)
            say(f"{name}: " + json.dumps({k: d.get(k) for k in ("privacy", "at", "status", "url", "publish_id") if k in d},
                                         ensure_ascii=False))
    return 0


def cmd_validate(a) -> int:
    ep = Episode(Path(a.episode), allow_draft=True, mock=a.mock)
    errors, warns = validate(ep)
    for e in errors:
        say(f"LỖI: {e}")
    for w in warns:
        say(f"cảnh báo: {w}")
    say(f"{ep.slug}: {len(errors)} lỗi, {len(warns)} cảnh báo")
    return 1 if errors else 0


def cmd_review(a) -> int:
    from .review import server

    run = _run(a.episode, mock=a.mock, publish_provider=a.publish_provider)
    if not (run.ep.out / f"{run.ep.slug}.mp4").exists():
        raise SystemExit("Chưa có video. Chạy `vf run` trước.")
    server.serve(run, port=a.port, open_browser=not a.no_browser)
    return 0


def cmd_publish(a) -> int:
    from .stages import publish

    if a.action == "login":
        from .providers import registry
        from .providers.base import Ctx
        from .core.ledger import Ledger, SpendGuard

        pack = Pack.by_name(a.target)
        led = Ledger(pack.runs_dir / "publish_ledger.jsonl")
        p = registry.create("publish", pack.cfg["publish"]["provider"], Ctx(led, SpendGuard(led), secrets_dir=FACTORY_ROOT / ".secrets"),
                            pack.cfg["publish"])
        r = p.login()
        say(f"đăng nhập xong: {r}")
        acc = p.account()
        say(f"tài khoản: {acc.get('nickname')} (@{acc.get('username')}), quyền riêng tư cho phép: {', '.join(acc.get('privacy_options', []))}")
        return 0
    if a.action == "scheduler":
        exe = Path(sys.executable).parent / "vf"
        plist = FACTORY_ROOT / "runs" / "com.videofactory.publish.plist"
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.videofactory.publish</string>
  <key>ProgramArguments</key><array><string>{exe}</string><string>publish</string><string>run-due</string></array>
  <key>WorkingDirectory</key><string>{FACTORY_ROOT}</string>
  <key>StartInterval</key><integer>600</integer>
  <key>StandardOutPath</key><string>{FACTORY_ROOT}/runs/publish-run-due.log</string>
  <key>StandardErrorPath</key><string>{FACTORY_ROOT}/runs/publish-run-due.log</string>
</dict></plist>
""")
        say(f"Đã viết {plist}.\nBật job nền (bạn tự chạy, factory không tự cài vào hệ thống):\n"
            f"  cp {plist} ~/Library/LaunchAgents/ && launchctl load ~/Library/LaunchAgents/com.videofactory.publish.plist\n"
            f"Tắt: launchctl unload ~/Library/LaunchAgents/com.videofactory.publish.plist")
        return 0
    if a.action == "run-due":
        packs = [a.pack] if a.pack else [p.name for p in packs_root().iterdir() if (p / "pack.json").exists() and not p.name.startswith("_")]
        todo = publish.due(packs)
        say(f"{len(todo)} bài đến giờ đăng")
        for spec in todo:
            try:
                res = publish.post(_run(str(spec)), dry_run=a.dry_run)
                say(f"  {spec.stem}: {res.get('status')} {res.get('url', '')}")
            except SystemExit as e:
                say(f"  {spec.stem}: không đăng: {e}")
        return 0
    if not a.target:
        raise SystemExit("Cần đường dẫn file tập.")
    run = _run(a.target, mock=a.mock, publish_provider=a.publish_provider)
    if a.action == "approve":
        rec = publish.consent(run, privacy=a.privacy or "", when=a.when, by="cli")
        say(f"đã ghi đồng ý đăng: {rec['privacy']}, lúc {rec['at']}, tài khoản {rec['account'].get('nickname')}")
    elif a.action == "post":
        res = publish.post(run, dry_run=a.dry_run, force=a.force, ignore_schedule=a.now)
        say(f"kết quả: {json.dumps(res, ensure_ascii=False)}")
    elif a.action == "status":
        f = publish.pub_dir(run.ep) / "result.json"
        if not f.exists():
            raise SystemExit("Tập này chưa đăng.")
        res = publish.refresh_status(run, read_json(f), run.provider("publish").account(), wait_s=0)
        say(f"trạng thái: {json.dumps(res, ensure_ascii=False)}")
    elif a.action == "prepare":
        pkg = publish.prepare(run, run.ep.out / f"{run.ep.slug}.mp4")
        say(f"gói đăng: {run.rel(publish.pub_dir(run.ep))} (lịch: {pkg['scheduled_at']})")
    return 0


def cmd_sheets(a) -> int:
    from .core.runner import Run
    from .stages.images import make_sheet

    pack = Pack.by_name(a.pack)
    eps = sorted(pack.episodes_dir.glob("*.json"))
    eps = [e for e in eps if not e.name.endswith(".draft.json")]
    if not eps:
        raise SystemExit("Pack chưa có file tập nào (cần một tập để lấy cấu hình).")
    run = Run(Episode(eps[0], pack=pack, mock=a.mock))
    keys = [k for k in pack.cfg.get("tokens", {}) if k != "STYLE" and not k.startswith("_")]
    for k in keys:
        say(f"{k}: {run.rel(make_sheet(run, k))}")
    say(f"chi phí: {run.ledger.summary()}")
    return 0


def cmd_draft(a) -> int:
    from .stages.draft import draft

    out = draft(Pack.by_name(a.pack), a.brief, a.slug, mock=a.mock, episode_no=a.episode)
    say(f"bản nháp: {out}")
    return 0


def cmd_new_pack(a) -> int:
    src = packs_root() / "_template"
    dst = packs_root() / a.name
    if dst.exists():
        raise SystemExit(f"{dst} đã có.")
    def skip_generated(d, names):  # never copy sheets made while testing the template into a new channel
        return [n for n in names if n != ".gitkeep"] if Path(d).name == "characters" else []

    shutil.copytree(src, dst, ignore=skip_generated)
    pj = dst / "pack.json"
    pj.write_text(pj.read_text(encoding="utf-8").replace("\"id\": \"_template\"", f"\"id\": \"{a.name}\""), encoding="utf-8")
    say(f"Đã tạo {dst}. Sửa pack.json, chép font vào fonts/, viết episodes/tap-01.json, rồi `vf run ... --mock`.")
    return 0


def cmd_providers(a) -> int:
    from .providers import registry

    registry.load_plugins([FACTORY_ROOT / "plugins"] + [p / "plugins" for p in packs_root().iterdir() if p.is_dir()])
    for cap, items in registry.available().items():
        say(f"{cap}:")
        for name, info in items:
            say(f"  - {name}: {json.dumps(info, ensure_ascii=False)}")
    return 0


def cmd_cost(a) -> int:
    from .core.ledger import Ledger

    pack = Pack.by_name(a.pack)
    total, credits = 0.0, 0
    for f in sorted(pack.runs_dir.glob("*/cost_ledger.jsonl")):
        led = Ledger(f)
        s = led.summary()
        total += s.get("TOTAL", 0) if "__mock" not in f.parent.name else 0
        credits += s.get("credits", 0) if "__mock" not in f.parent.name else 0
        say(f"{f.parent.name}: {json.dumps(s, ensure_ascii=False)}")
    say(f"TỔNG (không tính mock): ${total:.2f}" + (f" + {credits} credit" if credits else ""))
    return 0


def cmd_import(a) -> int:
    from .legacy import import_legacy

    rep = import_legacy(Path(a.src), Pack.by_name(a.pack), set(a.what.split(",")),
                        slugs=a.slugs.split(",") if a.slugs else None, overwrite=a.overwrite)
    for k, v in rep.items():
        if v:
            say(f"{k}: {len(v)}  {', '.join(map(str, v[:8]))}{' …' if len(v) > 8 else ''}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="vf", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("episode")
    r.add_argument("--approve", choices=["script", "images", "final"])
    r.add_argument("--yes", action="store_true", help="bỏ qua các cổng duyệt (không khuyên)")
    r.add_argument("--mock", action="store_true", help="chạy thử miễn phí, không gọi API")
    r.add_argument("--voice-replay", help="thư mục giọng có sẵn (<đoạn>.mp3 + <đoạn>.json)")
    r.add_argument("--draft-voice", action="store_true", help="bỏ bước đổi giọng, ra bản nháp giọng tạm")
    r.add_argument("--only", help="chỉ làm các shot này, ví dụ 03,05")
    r.add_argument("--max-usd", type=float, help="trần chi phí của lần chạy này (USD)")
    r.add_argument("--publish-provider", help="đổi plugin đăng bài cho lần chạy này (ví dụ mock)")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("status"); s.add_argument("episode"); s.set_defaults(fn=cmd_status)
    v = sub.add_parser("validate"); v.add_argument("episode"); v.add_argument("--mock", action="store_true"); v.set_defaults(fn=cmd_validate)
    rv = sub.add_parser("review")
    rv.add_argument("episode"); rv.add_argument("--port", type=int, default=0); rv.add_argument("--no-browser", action="store_true")
    rv.add_argument("--mock", action="store_true"); rv.add_argument("--publish-provider")
    rv.set_defaults(fn=cmd_review)
    p = sub.add_parser("publish")
    p.add_argument("action", choices=["login", "approve", "post", "status", "run-due", "scheduler", "prepare"])
    p.add_argument("target", nargs="?", help="file tập (approve/post/status/prepare) hoặc tên pack (login)")
    p.add_argument("--privacy"); p.add_argument("--when", default="scheduled")
    p.add_argument("--dry-run", action="store_true"); p.add_argument("--force", action="store_true")
    p.add_argument("--now", action="store_true", help="post: không chờ giờ trong lịch")
    p.add_argument("--pack"); p.add_argument("--mock", action="store_true"); p.add_argument("--publish-provider")
    p.set_defaults(fn=cmd_publish)
    sh = sub.add_parser("sheets"); sh.add_argument("pack"); sh.add_argument("--mock", action="store_true"); sh.set_defaults(fn=cmd_sheets)
    d = sub.add_parser("draft")
    d.add_argument("pack"); d.add_argument("--slug", required=True); d.add_argument("--brief", required=True)
    d.add_argument("--episode", type=int); d.add_argument("--mock", action="store_true"); d.set_defaults(fn=cmd_draft)
    n = sub.add_parser("new-pack"); n.add_argument("name"); n.set_defaults(fn=cmd_new_pack)
    pr = sub.add_parser("providers"); pr.set_defaults(fn=cmd_providers)
    c = sub.add_parser("cost"); c.add_argument("pack"); c.set_defaults(fn=cmd_cost)
    im = sub.add_parser("import-legacy")
    im.add_argument("--from", dest="src", required=True); im.add_argument("--pack", required=True)
    im.add_argument("--what", default="fonts,sheets,episodes,clips,fixtures"); im.add_argument("--slugs")
    im.add_argument("--overwrite", action="store_true"); im.set_defaults(fn=cmd_import)
    a = ap.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
