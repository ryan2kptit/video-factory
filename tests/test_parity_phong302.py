"""Factory vs live phong302-pipeline: same episode spec + the approved voice lines (replayed) must give the same
timeline (frame for frame) and the same on-screen text events (text, colour, slot, times within 1 ms).

Needs the fixtures copied by `vf import-legacy --what fonts,episodes,fixtures` (skipped otherwise). Tập 4 runs by
default; set VF_PARITY_ALL=1 to run all five (about 40 s each)."""
import os
from pathlib import Path

import pytest

from vfactory.core.config import Episode
from vfactory.core.runner import Run
from vfactory.legacy import FIXTURES, compare

ROOT = Path(__file__).resolve().parents[1]
SLUGS = ["tap-01", "tap-02", "tap-03", "tap-04", "tap-05"] if os.environ.get("VF_PARITY_ALL") else ["tap-04"]


@pytest.mark.parametrize("slug", SLUGS)
def test_timeline_and_overlays_match_live(slug):
    spec = ROOT / "packs" / "phong302" / "episodes" / f"{slug}.json"
    fx = FIXTURES / slug
    if not (spec.exists() and (fx / "expected" / "timeline.json").exists()):
        pytest.skip("run `vf import-legacy --from ~/Documents/phong302-pipeline --pack phong302` first")
    run = Run(Episode(spec, mock=True), voice_replay=fx / "voice")
    res = run.run()
    r = compare(fx / "expected", run.ep.dir)
    assert r["ok"], r["diffs"]
    exp = (fx / "expected" / "report.json")
    if exp.exists():
        import json

        assert abs(json.loads(exp.read_text())["seconds"] - res["report"]["seconds"]) <= 0.05
