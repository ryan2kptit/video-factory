import json
from pathlib import Path

import pytest

from conftest import ROOT, write_episode
from vfactory.core.config import Episode, Pack, SpecError, validate
from vfactory.core.gates import Gates
from vfactory.core.ledger import BudgetExceeded, Ledger, SpendGuard
from vfactory.core.util import deep_merge


def test_deep_merge_keeps_siblings():
    a = {"voice": {"gap_s": 0.3, "tts": {"provider": "xai", "speed": 1.1}}, "x": [1]}
    b = {"voice": {"tts": {"speed": 1.0}}, "x": [2]}
    assert deep_merge(a, b) == {"voice": {"gap_s": 0.3, "tts": {"provider": "xai", "speed": 1.0}}, "x": [2]}


def test_episode_overrides_and_paths(minipack):
    data = json.loads((minipack / "episodes" / "tap-01.json").read_text(encoding="utf-8"))
    data["voice"] = {"lead_in_s": 0.15}
    data["caption_replace"] = {"x": "y"}
    ep = Episode(write_episode(minipack, "tap-02", data))
    assert ep.cfg["voice"]["lead_in_s"] == 0.15 and ep.cfg["voice"]["gap_s"] == 0.3
    assert ep.caption_replace == {"x": "y"}
    assert ep.header == "TÊN SERIES · TẬP 1"
    p = ep.pack
    assert p.resolve("episodes/tap-01/work/clips/a.mp4") == p.runs_dir / "tap-01" / "work" / "clips" / "a.mp4"
    assert p.resolve("library/x.mp4") == p.dir / "library" / "x.mp4"


def test_new_pack_skips_generated_sheets(tmp_path, monkeypatch):
    import shutil

    from vfactory.cli import main

    packs = tmp_path / "packs"
    shutil.copytree(ROOT / "packs" / "_template", packs / "_template")
    (packs / "_template" / "characters" / "HERO.png").write_bytes(b"x")
    monkeypatch.setenv("VF_PACKS", str(packs))
    assert main(["new-pack", "kenh-moi"]) == 0
    assert [p.name for p in (packs / "kenh-moi" / "characters").iterdir()] == [".gitkeep"]
    assert json.loads((packs / "kenh-moi" / "pack.json").read_text(encoding="utf-8"))["id"] == "kenh-moi"


def test_saved_copy_and_draft_are_refused(minipack):
    src = (minipack / "episodes" / "tap-01.json").read_text(encoding="utf-8")
    (minipack / "episodes" / "tap-01.v3-old.json").write_text(src, encoding="utf-8")
    with pytest.raises(SpecError):
        Episode(minipack / "episodes" / "tap-01.v3-old.json")
    (minipack / "episodes" / "tap-09.draft.json").write_text(src, encoding="utf-8")
    with pytest.raises(SpecError):
        Episode(minipack / "episodes" / "tap-09.draft.json")
    assert Episode(minipack / "episodes" / "tap-09.draft.json", allow_draft=True).slug == "tap-09"


def test_validate_catches_broken_spec(minipack):
    bad = {"segments": [{"id": "v01", "text": "a"}, {"id": "v01", "text": "b"}],
           "shots": [{"id": "01", "segments": ["v09"], "image_prompt": "[STYLE] [NOBODY]", "motion": "m"},
                     {"id": "02", "type": "card", "card": "poster", "duration": 2},
                     {"id": "03", "segments": ["v01"], "reuse": "99"}],
           "twist_segment": "v42"}
    errors, _ = validate(Episode(write_episode(minipack, "tap-03", bad)))
    text = "\n".join(errors)
    for needle in ("trùng id", "v09", "[NOBODY]", "poster", "`99`", "v42"):
        assert needle in text, needle


@pytest.mark.parametrize("slug", ["tap-01", "tap-02", "tap-03", "tap-04", "tap-05"])
def test_phong302_episodes_validate(slug):
    f = ROOT / "packs" / "phong302" / "episodes" / f"{slug}.json"
    if not f.exists():
        pytest.skip("Phòng 302 episodes not imported (vf import-legacy)")
    errors, warns = validate(Episode(f, mock=True), check_files=False)
    assert errors == []


def test_gates_hash_binding(tmp_path):
    g = Gates(tmp_path, ["script", "images", "final"])
    assert g.ok("script", "h1") == (False, "pending")
    g.approve("script", "h1")
    assert g.ok("script", "h1") == (True, "approved")
    assert g.ok("script", "h2") == (True, "changed")  # warn only
    g.approve("final", "sha1")
    assert g.ok("final", "sha2") == (False, "changed")  # a new cut needs a new look
    strict = Gates(tmp_path, ["script", "images", "final"], strict=True)
    assert strict.ok("script", "h2") == (False, "changed")
    with pytest.raises(SystemExit):
        g.approve("nope", None)


def test_budget_guard_stops_before_the_call(tmp_path):
    led = Ledger(tmp_path / "l.jsonl")
    led.add("video", "m", 4.0, "api")
    g = SpendGuard(led, max_usd=5.0, max_credits=100)
    g.check("small", 0.5)
    with pytest.raises(BudgetExceeded):
        g.check("big", 1.5)
    g.check("clip a", 0.6, reserve=True)  # 4.0 + 0.6 booked
    with pytest.raises(BudgetExceeded):
        g.check("clip b", 0.6, reserve=True)
    g.release(0.6)
    g.check("clip b", 0.6)
    led.add("sts", "el", 0, "credits", credits=90)
    with pytest.raises(BudgetExceeded):
        g.check("convert", est_credits=20)
    assert SpendGuard(led, 0.0, mock=True).check("anything", 100) is None
