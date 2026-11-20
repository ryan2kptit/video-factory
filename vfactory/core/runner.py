"""One episode run: picks the providers for each stage, owns the ledger/budget/gates, runs the stages in order.

    script -> voice (+ vo check) -> timeline -> images [gate] -> clips (+ QA) -> assemble (+ final check)
           -> publish package -> [gate final / "Duyệt & đăng"] -> post (only with a person's consent record)
"""
from __future__ import annotations

from pathlib import Path

from ..providers import registry
from ..providers.base import Ctx
from ..render import cards
from ..render.overlays import Look
from .config import Episode
from .gates import Gates
from .ledger import Ledger, SpendGuard
from .util import FACTORY_ROOT, say, short_hash

# where each capability's settings live in the merged config
CAP_CONF = {"tts": ("voice", "tts"), "convert": ("voice", "convert"), "image": ("image",), "video": ("video",),
            "vision": ("vision",), "stt": ("stt",), "llm": ("llm",), "publish": ("publish",)}


class GateStop(Exception):
    """The run reached a review gate that is not approved yet. Not an error: the CLI prints the message, exits 0."""

    def __init__(self, gate: str, message: str):
        self.gate, self.message = gate, message
        super().__init__(message)


class Run:
    def __init__(self, ep: Episode, *, yes: bool = False, voice_replay: Path | None = None, draft_voice: bool = False,
                 only: set[str] | None = None, max_usd: float | None = None, publish_provider: str | None = None):
        self.ep = ep
        self.mock = ep.mock
        self.cfg = ep.cfg
        self.pack = ep.pack
        self.voice_replay = Path(voice_replay).resolve() if voice_replay else None
        self.draft_voice = draft_voice
        self.only = only
        self.publish_provider = publish_provider
        ep.ensure_dirs()
        self.ledger = Ledger(ep.dir / "cost_ledger.jsonl")
        b = self.cfg.get("budget") or {}
        self.guard = SpendGuard(self.ledger, max_usd if max_usd is not None else b.get("max_usd"), b.get("max_credits"),
                                mock=self.mock)
        self.ctx = Ctx(self.ledger, self.guard, limits=self.cfg.get("api_limits") or {}, tag=ep.slug, mock=self.mock,
                       secrets_dir=FACTORY_ROOT / ".secrets",
                       extra={"fonts_dir": self.pack.fonts_dir, "voice_cache": self.pack.dir / "voice_resolved.json",
                              "publish_dir": ep.out / "publish"})
        registry.load_plugins([FACTORY_ROOT / "plugins", self.pack.plugins_dir])
        cards.load_pack_cards(self.pack.dir)
        self.look = Look(self.cfg["look"], self.pack.fonts_dir)
        g = self.cfg["gates"]
        self.gates = Gates(ep.gates_dir, g["list"], yes=yes or self.mock, strict=bool(g.get("strict")))
        self._prov: dict = {}

    # ----------------------------------------------------------- providers
    def conf(self, cap: str) -> dict:
        node = self.cfg
        for k in CAP_CONF[cap]:
            node = (node or {}).get(k) if isinstance(node, dict) else None
        return dict(node or {})

    def provider(self, cap: str):
        if cap in self._prov:
            return self._prov[cap]
        conf = self.conf(cap)
        name = conf.get("provider")
        if cap == "tts" and self.voice_replay:
            name, conf = "replay", {**conf, "dir": str(self.voice_replay)}
        elif cap == "publish" and self.publish_provider:
            name = self.publish_provider
        elif self.mock:
            name = "mock"
        if not name:
            raise SystemExit(f"Pack chưa chọn plugin cho năng lực `{cap}` ({'.'.join(CAP_CONF[cap])}.provider).")
        p = registry.create(cap, name, self.ctx, conf)
        self._prov[cap] = p
        return p

    # --------------------------------------------------------------- hashes
    def script_hash(self) -> str:
        return short_hash({"segments": self.ep.segments, "shots": self.ep.shots})

    def stop(self, gate: str, what: str) -> None:
        rel = self.ep.path
        try:
            rel = self.ep.path.relative_to(FACTORY_ROOT)
        except ValueError:
            pass
        raise GateStop(gate, f"\n== CỔNG DUYỆT '{gate}' ==\n{what}\nDuyệt rồi chạy tiếp:  vf run {rel} --approve {gate}")

    def check_gate(self, gate: str, h: str | None, what: str) -> None:
        ok, st = self.gates.ok(gate, h)
        if st == "changed":
            say(f"  CHÚ Ý: nội dung của cổng '{gate}' đã đổi sau khi duyệt." + ("" if ok else " Cần duyệt lại."))
        if not ok:
            self.stop(gate, what)

    def rel(self, p: Path) -> str:
        try:
            return str(Path(p).relative_to(FACTORY_ROOT))
        except ValueError:
            return str(p)

    # ------------------------------------------------------------------ run
    def run(self) -> dict:
        from ..qa import final_check
        from ..stages import assemble, clips, images, publish, script, voice

        ep = self.ep
        say(f"[{ep.pack.name}/{ep.slug}] cổng 1: script{' (MOCK, miễn phí)' if self.mock else ''}")
        script.stage(self)
        say(f"[{ep.slug}] giọng đọc")
        tts = voice.stage(self)
        vo_rows = voice.vo_check(self, tts)
        tl = voice.timeline(self, tts)
        say(f"  timeline: {tl['total']:.1f}s, {len(tl['shots'])} shot")
        say(f"[{ep.slug}] ảnh (+ cổng images)")
        chosen = images.stage(self)
        say(f"[{ep.slug}] clip")
        clip_map = clips.stage(self, chosen, tl)
        say(f"[{ep.slug}] dựng")
        final = assemble.stage(self, tts, tl, clip_map)
        if self.draft_voice:
            draft = ep.out / f"{ep.slug}_NHAP-giong-tam.mp4"
            final.replace(draft)
            say(f"  -> {self.rel(draft)}  BẢN NHÁP giọng tạm (chưa đổi giọng). Không qua được cổng final; "
                f"chạy lại không có --draft-voice khi đủ credit.")
            return {"video": draft, "draft": True}
        fc = final_check.run(self, final, tl)
        rep = assemble.report(self, final, tl, fc)
        pkg = publish.prepare(self, final, tl)
        sha = pkg["video_sha256"]
        flagged = [r["segment"] for r in vo_rows if r["flags"]]
        note = (f"\nKiểm giọng: nghe lại {', '.join(flagged)} ({self.rel(ep.review / 'vo_check.md')})." if flagged else "")
        note += "".join(f"\nKiểm final: {w}" for w in fc["warnings"])
        if self.cfg["publish"].get("auto") and not self.mock:
            what = (f"Mở trang Duyệt & đăng:  vf review {self.rel(ep.path)}\n"
                    f"(hoặc xem {self.rel(final)} và {self.rel(ep.review / 'final_frames.jpg')}, rồi --approve final "
                    f"để chỉ duyệt, chưa đăng){note}")
        else:
            what = f"Xem {self.rel(final)} và {self.rel(ep.review / 'final_frames.jpg')}.{note}"
        self.check_gate("final", sha, what)
        (ep.out / f"{ep.slug}.APPROVED").write_text(f"approved {sha}\n")
        if self.mock:  # end-to-end dry run: consent + post with the mock publisher (fake posts skip dedup/daily cap)
            publish.consent(self, privacy="SELF_ONLY", when="now", by="mock-run")
            res = publish.post(self, force=True, wait_s=0)
            say(f"  đăng (mock): {res.get('status')} {res.get('url', '')}")
        else:
            say("Đã duyệt. Đăng bài: `vf review` (trang Duyệt & đăng) hoặc `vf publish approve` rồi `vf publish post`.")
        return {"video": final, "report": rep, "package": pkg}
