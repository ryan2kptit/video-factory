"""Channel packs and episode specs: loading, config merging, path resolution, validation.

Merge order: vfactory/defaults.json -> packs/<channel>/pack.json -> the episode's own override blocks.
"""
from __future__ import annotations

import os
import re
from functools import cached_property
from pathlib import Path

from .util import FACTORY_ROOT, deep_merge, read_json

DEFAULTS_PATH = Path(__file__).resolve().parents[1] / "defaults.json"
# blocks of an episode spec that override the pack config for that episode only
EPISODE_OVERRIDES = ("voice", "video", "image", "vision", "look", "captions", "publish", "budget", "qa", "gates", "lint")
SPEC_VERSION = 1


def defaults() -> dict:
    return read_json(DEFAULTS_PATH)


def runs_root() -> Path:
    return Path(os.environ.get("VF_RUNS") or FACTORY_ROOT / "runs")


def packs_root() -> Path:
    return Path(os.environ.get("VF_PACKS") or FACTORY_ROOT / "packs")


class SpecError(SystemExit):
    pass


class Pack:
    def __init__(self, directory: Path):
        self.dir = Path(directory).resolve()
        f = self.dir / "pack.json"
        if not f.exists():
            raise SpecError(f"Không thấy {f}. Một pack cần file pack.json (xem packs/_template).")
        self.raw = read_json(f)
        self.cfg = deep_merge(defaults(), self.raw)
        self.name = self.raw.get("id") or self.dir.name

    @classmethod
    def by_name(cls, name_or_path: str) -> "Pack":
        p = Path(name_or_path)
        if (p / "pack.json").exists():
            return cls(p)
        return cls(packs_root() / name_or_path)

    fonts_dir = property(lambda self: self.dir / "fonts")
    characters_dir = property(lambda self: self.dir / "characters")
    library_dir = property(lambda self: self.dir / "library")
    episodes_dir = property(lambda self: self.dir / "episodes")
    plugins_dir = property(lambda self: self.dir / "plugins")

    @property
    def runs_dir(self) -> Path:
        return runs_root() / self.name

    def resolve(self, p: str | Path) -> Path:
        """Paths in pack.json and episode specs.
        - absolute: as is
        - 'episodes/<slug>/work/...' (phong302-pipeline style): runs/<pack>/<slug>/work/...
        - 'run:<slug>/...': runs/<pack>/<slug>/...
        - anything else: relative to the pack folder (library/x.mp4, music/x.mp3, fonts/...)."""
        s = str(p)
        if os.path.isabs(s):
            return Path(s)
        m = re.match(r"episodes/([^/]+)/(work|out)/(.+)$", s)
        if m:
            return self.runs_dir / m.group(1) / m.group(2) / m.group(3)
        if s.startswith("run:"):
            return self.runs_dir / s[4:]
        return self.dir / s


class Episode:
    """One episode spec inside a pack, with its merged config and run folders."""

    def __init__(self, path: Path, pack: Pack | None = None, mock: bool = False, allow_draft: bool = False):
        self.path = Path(path).resolve()
        if not self.path.exists():
            raise SpecError(f"Không thấy file tập {self.path}")
        self.data = read_json(self.path)
        self.pack = pack or Pack(self._find_pack_dir())
        name = self.path.name
        self.is_draft = name.endswith(".draft.json")
        self.slug = name[: -len(".draft.json")] if self.is_draft else self.path.stem
        if self.is_draft and not allow_draft:
            raise SpecError(f"{name} là bản nháp (draft). Kiểm bằng `vf validate`, sửa xong thì đổi tên thành "
                            f"{self.slug}.json rồi mới chạy.")
        if "." in self.slug:
            # saved copies are named tap-01.v3-xxx.json; the run folder is named after the file, so a copy would start
            # from an empty cache and pay for every voice line again (phong302-pipeline, 2026-11-14: 1,464 credits lost)
            raise SpecError(f"{name} có dấu chấm trong tên, giống bản sao lưu của một tập. Nó sẽ có thư mục chạy rỗng và "
                            f"mua lại mọi đoạn giọng, ảnh, clip. Hãy chạy file tập thật.")
        self.mock = mock
        over = {k: self.data[k] for k in EPISODE_OVERRIDES if k in self.data}
        self.cfg = deep_merge(self.pack.cfg, over)
        # captions.replace: pack-wide pairs + the episode's own (episode wins); phong302 spells it caption_replace
        rep = dict(self.cfg["captions"].get("replace") or {})
        rep.update(self.data.get("caption_replace") or {})
        self.caption_replace = rep
        self.dir = self.pack.runs_dir / (self.slug + ("__mock" if mock else ""))
        self.work, self.out, self.review, self.gates_dir = (self.dir / d for d in ("work", "out", "review", "gates"))

    def _find_pack_dir(self) -> Path:
        for d in [self.path.parent, *self.path.parents]:
            if (d / "pack.json").exists():
                return d
        raise SpecError(f"{self.path} không nằm trong một pack (không thấy pack.json ở thư mục cha). "
                        f"Đặt file tập ở packs/<kênh>/episodes/.")

    def ensure_dirs(self) -> None:
        for d in (self.work, self.out, self.review, self.gates_dir):
            d.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ spec views
    @property
    def segments(self) -> list[dict]:
        return self.data.get("segments", [])

    @cached_property
    def seg_by_id(self) -> dict[str, dict]:
        return {s["id"]: s for s in self.segments}

    @property
    def shots(self) -> list[dict]:
        return self.data.get("shots", [])

    @cached_property
    def shot_by_id(self) -> dict[str, dict]:
        return {s["id"]: s for s in self.shots}

    @property
    def header(self) -> str | None:
        if self.data.get("header"):
            return self.data["header"]
        tmpl = self.cfg["channel"].get("header_template")
        if tmpl:
            return tmpl.format(episode=self.data.get("episode", ""), title=self.data.get("title", ""),
                               series=self.data.get("series") or self.cfg["channel"].get("series", ""))
        return None

    def ai_shots(self, only: set[str] | None = None) -> list[dict]:
        out = [s for s in self.shots if s.get("type", "ai") == "ai" and not s.get("reuse")
               and not s.get("source_clip") and not s.get("montage")]
        if only:
            out = [s for s in out if s["id"] in only]
        return out

    def tokens(self) -> dict[str, str]:
        from ..text.timing import merged_tokens

        return merged_tokens(self.cfg.get("tokens", {}), self.cfg.get("token_addenda"))


# ------------------------------------------------------------------ validation
def validate(ep: Episode, check_files: bool = True) -> tuple[list[str], list[str]]:
    """Free checks before anything is paid. Returns (errors, warnings); errors stop a run."""
    from ..text import lint
    from ..text.timing import strip_tags

    errors: list[str] = []
    warns: list[str] = []
    d = ep.data
    segs, shots = ep.segments, ep.shots
    if not segs:
        errors.append("file tập không có `segments` (lời đọc).")
    if not shots:
        errors.append("file tập không có `shots`.")
    ids = [s.get("id") for s in segs]
    for i in {x for x in ids if ids.count(x) > 1}:
        errors.append(f"đoạn lời `{i}` bị trùng id.")
    for s in segs:
        if not s.get("id") or not str(s.get("text", "")).strip():
            errors.append(f"đoạn lời {s.get('id', '?')}: thiếu id hoặc lời.")
    sids = [s.get("id") for s in shots]
    for i in {x for x in sids if sids.count(x) > 1}:
        errors.append(f"shot `{i}` bị trùng id.")
    tokens = ep.tokens()
    cards = ep.cfg.get("cards", {})
    used: dict[str, str] = {}
    generated = {s["id"] for s in ep.ai_shots()}
    for sh in shots:
        sid = sh.get("id", "?")
        kind = sh.get("type", "ai")
        if kind == "card":
            if "duration" not in sh:
                errors.append(f"shot {sid}: thẻ thiếu `duration` (giây).")
            name = sh.get("card")
            if name not in cards:
                errors.append(f"shot {sid}: kiểu thẻ `{name}` không có trong pack (`cards`: {', '.join(cards)}).")
            continue
        if kind != "ai":
            errors.append(f"shot {sid}: `type` chỉ nhận \"ai\" hoặc \"card\", không nhận \"{kind}\".")
            continue
        if not sh.get("segments"):
            errors.append(f"shot {sid}: thiếu `segments` (shot nào có lời thì mới tính được độ dài).")
        for seg_id in sh.get("segments", []):
            if seg_id not in ep.seg_by_id:
                errors.append(f"shot {sid}: gọi đoạn lời `{seg_id}` không có trong `segments`.")
            elif seg_id in used:
                errors.append(f"đoạn lời `{seg_id}` nằm ở cả shot {used[seg_id]} và shot {sid}.")
            else:
                used[seg_id] = sid
        if sh.get("reuse"):
            if sh["reuse"] not in generated:
                errors.append(f"shot {sid}: `reuse` trỏ tới shot `{sh['reuse']}`, nhưng shot đó không tự tạo clip.")
        elif sh.get("source_clip") or sh.get("montage"):
            srcs = [sh["source_clip"]] if sh.get("source_clip") else [m.get("source_clip") for m in sh["montage"]]
            for src in srcs:
                if not src:
                    errors.append(f"shot {sid}: montage thiếu `source_clip`.")
                elif check_files and not ep.pack.resolve(src).exists():
                    (warns if ep.mock else errors).append(
                        f"shot {sid}: không thấy clip nguồn `{src}` (tìm ở {ep.pack.resolve(src)}).")
        else:
            if not sh.get("image_prompt"):
                errors.append(f"shot {sid}: thiếu `image_prompt`.")
            if not sh.get("motion") and sh.get("animate") != "still":
                errors.append(f"shot {sid}: thiếu `motion` (hoặc đặt \"animate\": \"still\").")
            for tok in re.findall(r"\[([A-Z_]+)\]", sh.get("image_prompt", "")):
                if tok not in tokens:
                    errors.append(f"shot {sid}: token [{tok}] không có trong `tokens` của pack.")
            for c in sh.get("characters", []):
                if c not in tokens:
                    errors.append(f"shot {sid}: nhân vật `{c}` không có trong `tokens` của pack.")
        # labels timed to a phrase of this shot's VO
        vo = " ".join(strip_tags(ep.seg_by_id[x]["text"]) for x in sh.get("segments", []) if x in ep.seg_by_id).lower()
        needles = [sh.get("tag_at")] + [t.get("at") for t in sh.get("tags", [])] + [p.get("at") for p in sh.get("popups", [])]
        for n in filter(None, needles):
            if n.lower() not in vo:
                warns.append(f"shot {sid}: không thấy \"{n}\" trong lời của shot, chữ sẽ hiện từ đầu shot.")
        for p in sh.get("popups", []):
            if len(p.get("text", "")) > int(ep.cfg["lint"].get("popup_max_chars", 34)):
                warns.append(f"shot {sid}: popup \"{p['text']}\" dài, sẽ thu nhỏ hoặc xuống dòng.")
    for s in segs:
        if s.get("id") not in used:
            warns.append(f"đoạn lời `{s.get('id')}` không thuộc shot nào, nên sẽ không có trong video.")
    if d.get("twist_segment") and d["twist_segment"] not in ep.seg_by_id:
        errors.append(f"`twist_segment` `{d['twist_segment']}` không có trong `segments`.")
    warns += [f"giọng: {w}" for w in lint.dialect(ep)]
    warns += [f"chuyển động: {w}" for w in lint.motion(ep)]
    return errors, warns
