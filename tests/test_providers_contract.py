"""Provider contract: every capability has its interface, the built-in plugins register, and a provider's output
has the shape the stages rely on. A new plugin can reuse `check_*` here against its own fake responses."""
from pathlib import Path

import pytest

from vfactory.core.ledger import Ledger, SpendGuard
from vfactory.providers import registry
from vfactory.providers.base import Ctx

ROOT = Path(__file__).resolve().parents[1]


def ctx(tmp_path) -> Ctx:
    led = Ledger(tmp_path / "ledger.jsonl")
    return Ctx(led, SpendGuard(led, mock=True), mock=True, extra={"fonts_dir": ROOT / "packs" / "_template" / "fonts",
                                                                  "publish_dir": tmp_path / "pub"})


def check_tts(r: dict) -> None:
    assert isinstance(r["audio"], bytes) and len(r["audio"]) > 100
    assert len(r["chars"]) == len(r["times"]) and all(len(t) == 2 and t[0] <= t[1] for t in r["times"])


def check_publish_account(a: dict) -> None:
    for k in ("nickname", "privacy_options", "comment_disabled", "duet_disabled", "stitch_disabled"):
        assert k in a
    assert isinstance(a["privacy_options"], list) and a["privacy_options"]


def test_builtin_plugins_cover_every_capability():
    av = registry.available()
    for cap in registry.CAPABILITIES:
        assert "mock" in [n for n, _ in av[cap]] or cap == "convert" and av[cap], cap
    real = {(c, n) for c, items in av.items() for n, _ in items}
    for need in [("tts", "xai"), ("tts", "elevenlabs"), ("convert", "elevenlabs"), ("image", "xai"), ("video", "xai"),
                 ("vision", "xai"), ("stt", "xai"), ("llm", "xai"), ("publish", "tiktok"), ("tts", "replay")]:
        assert need in real, need


def test_unknown_plugin_message():
    with pytest.raises(SystemExit) as e:
        registry.get("video", "kling")
    assert "plugins/" in str(e.value)


def test_mock_outputs_match_contract(tmp_path):
    c = ctx(tmp_path)
    tts = registry.create("tts", "mock", c, {"sine": True})
    check_tts(tts.synthesize("Xin chào các bạn.", seg_id="v01", language="vi", voice=None))
    img = registry.create("image", "mock", c)
    outs = img.generate("p", n=2, aspect_ratio="9:16", model="m", resolution="1k", tag="t:01")
    assert len(outs) == 2 and outs[0][:4] == b"\x89PNG"
    p = tmp_path / "a.png"
    p.write_bytes(outs[0])
    vid = registry.create("video", "mock", c)
    job = vid.start("motion", image=p, duration=2, resolution="720p", aspect_ratio="9:16", model="m")
    res = vid.wait(job, tag="t", model="m")
    dest = vid.download(res, tmp_path / "c.mp4")
    assert dest.exists() and dest.stat().st_size > 1000
    vis = registry.create("vision", "mock", c).ask_json("q", [p, p], model="m")
    assert "candidates" in vis and "severity" in vis
    pub = registry.create("publish", "mock", c)
    check_publish_account(pub.account())


def test_plugin_folder_is_loaded(tmp_path):
    d = tmp_path / "plugins"
    d.mkdir()
    (d / "_skeleton.py").write_text("raise RuntimeError('templates must not load')\n")
    (d / "fakevid.py").write_text(
        "from vfactory.providers.base import VideoProvider\n"
        "from vfactory.providers.registry import register\n"
        "@register('video', 'fakevid')\n"
        "class V(VideoProvider):\n    info = {'durations': [1, 10]}\n")
    registry.load_plugins([d])
    assert registry.get("video", "fakevid").info["durations"] == [1, 10]


def test_example_plugin_template_is_valid_python():
    src = (ROOT / "plugins" / "_mau_video.py").read_text(encoding="utf-8")
    compile(src, "_mau_video.py", "exec")


def test_xai_needs_no_key_until_a_paid_call(tmp_path):
    c = ctx(tmp_path)
    img = registry.create("image", "xai", c)
    assert img.estimate(n=2, model="grok-imagine-image-2.0") == pytest.approx(0.08)
    vid = registry.create("video", "xai", c)
    assert vid.estimate(seconds=10, model="grok-imagine-video-1.5-lite") == pytest.approx(0.315)
