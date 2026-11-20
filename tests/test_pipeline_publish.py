"""End-to-end on the template pack (mock providers, sine voice): video, package, mock post, and the publishing
rules; plus the gates/budget/no-key behaviour of a real (non-mock) run, which must stop before sending anything."""
import json
import threading
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

from vfactory.core.config import Episode
from vfactory.core.ledger import BudgetExceeded
from vfactory.core.runner import GateStop, Run
from vfactory.core.util import read_json, sha256_file, write_json
from vfactory.stages import publish


def mock_run(minipack):
    run = Run(Episode(minipack / "episodes" / "tap-01.json", mock=True))
    res = run.run()
    return run, res


def test_mock_pipeline_and_publish_rules(minipack):
    run, res = mock_run(minipack)
    ep = run.ep
    video = res["video"]
    assert video.exists()
    rep = read_json(ep.out / "tap-01.report.json")
    assert (rep["width"], rep["height"], rep["fps"]) == (1080, 1920, "30/1")
    tl = read_json(ep.work / "timeline.json")
    assert [s["frames"] for s in tl["shots"] if s["id"] == "04"] == [90]  # 3 s card
    assert tl["mute"], "twist pause before v03"
    ev = read_json(ep.work / "overlay_events.json")
    assert any(e["kind"] == "popup" and e["text"] == "-200.000Đ" for e in ev)
    assert any(e["kind"] == "caption" and "200.000đ" in e["text"] for e in ev)
    assert any(e["kind"] == "header" and e["text"] == "TÊN SERIES · TẬP 1" for e in ev)
    pd = publish.pub_dir(ep)
    for f in ("package.json", "caption.txt", "cover.jpg", "checklist.md", "consent.json", "result.json", "mock_request.json"):
        assert (pd / f).exists(), f
    assert "#tapmau" in (pd / "caption.txt").read_text(encoding="utf-8")
    req = read_json(pd / "mock_request.json")["post_info"]
    assert req["is_aigc"] is True and req["privacy_level"] == "SELF_ONLY"
    assert read_json(pd / "result.json")["status"] == "PUBLISH_COMPLETE"
    rows = publish.log_rows(publish.posts_log(run))
    assert [r["status"] for r in rows] == ["STARTED", "PUBLISH_COMPLETE"]

    # same video, same account: refused; --force posts again
    with pytest.raises(publish.PublishRefused, match="đã đăng"):
        publish.post(run)
    assert publish.post(run, force=True)["status"] == "PUBLISH_COMPLETE"

    # consent rules
    with pytest.raises(publish.PublishRefused, match="quyền riêng tư"):
        publish.consent(run, privacy="")
    with pytest.raises(publish.PublishRefused, match="AI-generated"):
        publish.consent(run, privacy="SELF_ONLY", labels={"aigc": False})
    with pytest.raises(publish.PublishRefused, match="Branded"):
        publish.consent(run, privacy="SELF_ONLY", labels={"brand_content": True})
    with pytest.raises(publish.PublishRefused, match="không có trong danh sách"):
        publish.consent(run, privacy="FRIENDS_OF_FRIENDS")

    # scheduled in the future: not posted early
    later = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    publish.consent(run, privacy="PUBLIC_TO_EVERYONE", when=later)
    with pytest.raises(publish.PublishRefused, match="Chưa tới giờ"):
        publish.post(run, force=True)

    # the file changed after consent: refused
    publish.consent(run, privacy="SELF_ONLY", when="now")
    with open(video, "ab") as f:
        f.write(b"\0")
    with pytest.raises(publish.PublishRefused, match="đã đổi"):
        publish.post(run, force=True)


def test_due_lists_only_consented_and_time_reached(minipack):
    from vfactory.core.config import Pack

    pack = Pack(minipack)
    pd = pack.runs_dir / "tap-01" / "out" / "publish"
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    write_json(pd / "consent.json", {"at": past, "video_sha256": "x", "privacy": "SELF_ONLY"})
    assert [p.stem for p in publish.due([pack])] == ["tap-01"]
    write_json(pd / "result.json", {"status": "PUBLISH_COMPLETE"})
    assert publish.due([pack]) == []
    (pd / "result.json").unlink()
    write_json(pd / "consent.json", {"at": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()})
    assert publish.due([pack]) == []


def test_next_slot_follows_schedule():
    sched = {"days": ["mon", "wed", "fri"], "time": "19:30", "tz": "Asia/Ho_Chi_Minh"}
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)  # Friday 19:00 in Hà Nội
    slot = publish.next_slot(sched, now)
    assert slot.isoformat() == "2026-11-20T19:30:00+07:00"
    slot2 = publish.next_slot(sched, datetime(2026, 11, 20, 13, 0, tzinfo=timezone.utc))  # 20:00 Friday
    assert slot2.isoformat() == "2026-11-23T19:30:00+07:00"
    assert publish.next_slot({"days": []}) is None


def test_real_run_stops_at_script_gate_then_before_any_paid_call(minipack):
    ep_path = minipack / "episodes" / "tap-01.json"
    run = Run(Episode(ep_path), publish_provider="mock")
    with pytest.raises(GateStop) as g:
        run.run()
    assert g.value.gate == "script"
    md = (run.ep.review / "script.md").read_text(encoding="utf-8")
    assert "Chi phí ước tính" in md and "Tổng" in md
    assert run.ledger.rows() == []
    run.gates.approve("script", run.script_hash())
    # budget smaller than the first paid call (one TTS line, ~$0.0008): refused before the key is even looked up
    with pytest.raises(BudgetExceeded):
        Run(Episode(ep_path), max_usd=0.0001, publish_provider="mock").run()
    # no key in the environment: stops with a message, nothing sent, nothing recorded
    run2 = Run(Episode(ep_path), publish_provider="mock")
    with pytest.raises(SystemExit, match="XAI_API_KEY"):
        run2.run()
    assert run2.ledger.rows() == []


def test_review_page(minipack):
    from vfactory.review import server

    run, res = mock_run(minipack)
    pd = publish.pub_dir(run.ep)
    for f in (pd / "result.json", pd / "consent.json", publish.posts_log(run)):
        f.unlink()
    srv, url = server.serve(run, open_browser=False, once=True)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base, token = url.split("/?t=")
    try:
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"{base}/data?t=wrong")
        data = json.loads(urllib.request.urlopen(f"{base}/data?t={token}").read())
        assert data["account"]["privacy_options"] and data["package"]["labels"]["aigc"] is True
        html = urllib.request.urlopen(f"{base}/?t={token}").read().decode()
        assert "Chọn quyền riêng tư" in html and "Music Usage Confirmation" in html

        def post(body):
            req = urllib.request.Request(f"{base}/?t={token}", data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                return 200, json.loads(urllib.request.urlopen(req).read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        code, j = post({"action": "approve_and_post", "privacy": "SELF_ONLY", "when": "now"})
        assert code == 400 and "đồng ý" in j["error"]
        code, j = post({"action": "approve_and_post", "consent": True, "privacy": "", "when": "now"})
        assert code == 400
        code, j = post({"action": "approve_and_post", "consent": True, "privacy": "SELF_ONLY", "when": "now",
                        "caption": "Caption đã sửa", "labels": {"aigc": True}, "disclose": False,
                        "interactions": {"comment": True}, "wait_s": 0})
        assert code == 200 and j["posted"] and j["result"]["status"] == "PUBLISH_COMPLETE"
        assert read_json(pd / "consent.json")["caption"] == "Caption đã sửa"
        assert run.gates.status("final", sha256_file(res["video"])) == "approved"
    finally:
        srv.shutdown()
