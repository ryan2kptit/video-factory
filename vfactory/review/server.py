"""The "Duyệt & đăng" page: a small web server on 127.0.0.1 only, with a random token in the URL.

It follows TikTok's Content Sharing Guidelines for posting apps: shows the account that will receive the post
(fresh creator info), privacy picked by the person from the allowed list with no default, interaction toggles
unchecked by default (disabled ones greyed), commercial-content disclosure off by default, editable caption,
consent sentence right before the button, nothing sent before the click, processing notice and status after.
"""
from __future__ import annotations

import http.server
import json
import secrets
import threading
import urllib.parse
import webbrowser
from pathlib import Path

from ..core.util import read_json
from ..stages import publish

PAGE = Path(__file__).with_name("page.html")
PRIVACY_VI = {"PUBLIC_TO_EVERYONE": "Mọi người", "MUTUAL_FOLLOW_FRIENDS": "Bạn bè (theo dõi nhau)",
              "FOLLOWER_OF_CREATOR": "Người theo dõi", "SELF_ONLY": "Chỉ mình tôi"}


def page_data(run) -> dict:
    ep = run.ep
    final = ep.out / f"{ep.slug}.mp4"
    pkg_f = publish.pub_dir(ep) / "package.json"
    pkg = read_json(pkg_f) if pkg_f.exists() else publish.prepare(run, final)
    acc = run.provider("publish").account()
    notes = list(pkg.get("warnings", []))
    rep_f = ep.out / f"{ep.slug}.report.json"
    if rep_f.exists():
        notes += [f"Kiểm final: {w}" for w in read_json(rep_f).get("final_check", {}).get("warnings", [])]
    vo = ep.review / "vo_check.md"
    if vo.exists() and "| Đoạn | Cần nghe |" in vo.read_text(encoding="utf-8"):
        notes.append("Kiểm giọng có đoạn cần nghe lại: xem review/vo_check.md")
    qa = ep.review / "clips_qa.md"
    if qa.exists() and ("KHÔNG" in qa.read_text(encoding="utf-8") or "CHƯA KIỂM" in qa.read_text(encoding="utf-8")):
        notes.append("Kiểm clip có clip lỗi hoặc chưa kiểm: xem review/clips_qa.md")
    res_f = publish.pub_dir(ep) / "result.json"
    return {"slug": ep.slug, "title": ep.data.get("title", ""), "pack": ep.pack.name, "package": pkg, "account": acc,
            "privacy_vi": PRIVACY_VI, "notes": notes, "provider": run.provider("publish").name,
            "provider_info": run.provider("publish").info, "auto": bool(run.cfg["publish"].get("auto")),
            "final_status": run.gates.status("final", pkg["video_sha256"]),
            "result": read_json(res_f) if res_f.exists() else None}


def make_handler(run, token: str):
    ep = run.ep

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _ok_token(self) -> bool:
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            if q.get("t") != token:
                self.send_error(403, "wrong token")
                return False
            return True

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _file(self, f: Path, ctype: str):
            if not f.exists():
                return self.send_error(404)
            size = f.stat().st_size
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
                a, _, b = rng[6:].partition("-")
                a = int(a or 0)
                b = int(b) if b else size - 1
                with open(f, "rb") as fh:
                    fh.seek(a)
                    data = fh.read(b - a + 1)
                return self._send(206, data, ctype, {"Content-Range": f"bytes {a}-{b}/{size}", "Accept-Ranges": "bytes"})
            self._send(200, f.read_bytes(), ctype, {"Accept-Ranges": "bytes"})

        def do_GET(self):  # noqa: N802
            if not self._ok_token():
                return
            path = urllib.parse.urlparse(self.path).path
            if path == "/":
                html = PAGE.read_text(encoding="utf-8").replace("__TOKEN__", token)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            if path == "/data":
                return self._send(200, json.dumps(page_data(run), ensure_ascii=False).encode("utf-8"), "application/json")
            if path == "/video":
                return self._file(ep.out / f"{ep.slug}.mp4", "video/mp4")
            if path == "/cover":
                return self._file(publish.pub_dir(ep) / "cover.jpg", "image/jpeg")
            if path == "/frames":
                return self._file(ep.review / "final_frames.jpg", "image/jpeg")
            self.send_error(404)

        def do_POST(self):  # noqa: N802
            if not self._ok_token():
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
                out = handle_action(run, body)
                return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json")
            except SystemExit as e:
                return self._send(400, json.dumps({"error": str(e)}, ensure_ascii=False).encode("utf-8"), "application/json")
            except Exception as e:  # show the reason on the page instead of a dead button
                return self._send(500, json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False).encode("utf-8"),
                                  "application/json")

    return H


def handle_action(run, body: dict) -> dict:
    """approve_only: final gate for this file. approve_and_post: consent record (+ post now, or queued)."""
    ep = run.ep
    final = ep.out / f"{ep.slug}.mp4"
    from ..core.util import sha256_file

    if body.get("action") == "approve_only":
        run.gates.approve("final", sha256_file(final), by="review-page")
        (ep.out / f"{ep.slug}.APPROVED").write_text(f"approved {sha256_file(final)}\n")
        return {"ok": True, "message": "Đã duyệt bản cuối. Chưa đăng."}
    if body.get("action") != "approve_and_post":
        raise SystemExit("hành động không hợp lệ")
    if not body.get("consent"):
        raise SystemExit("Cần đánh dấu đồng ý trước khi đăng.")
    labels = body.get("labels") or {}
    if body.get("disclose") and not (labels.get("brand_organic") or labels.get("brand_content")):
        raise SystemExit("Đã bật công khai nội dung thương mại thì phải chọn Your brand hoặc Branded content.")
    if not body.get("disclose"):
        labels = {**labels, "brand_organic": False, "brand_content": False}
    rec = publish.consent(run, privacy=body.get("privacy", ""), when=body.get("when", "scheduled"),
                          caption=body.get("caption"), interactions=body.get("interactions"), labels=labels,
                          by="review-page")
    from datetime import datetime, timezone

    if datetime.fromisoformat(rec["at"]) <= datetime.now(timezone.utc):
        res = publish.post(run, wait_s=float(body.get("wait_s", 120)))
        return {"ok": True, "posted": True, "result": res,
                "message": "Đã gửi lên. TikTok có thể cần vài phút xử lý trước khi bài hiện ra."}
    return {"ok": True, "posted": False, "at": rec["at"],
            "message": f"Đã duyệt và xếp lịch đăng lúc {rec['at']}. Máy cần bật, job `vf publish run-due` sẽ đăng."}


def serve(run, port: int = 0, open_browser: bool = True, once: bool = False):
    token = secrets.token_urlsafe(18)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), make_handler(run, token))
    url = f"http://127.0.0.1:{srv.server_address[1]}/?t={token}"
    print(f"Trang Duyệt & đăng: {url}\n(Ctrl+C để tắt)", flush=True)
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    if once:
        return srv, url
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return srv, url
