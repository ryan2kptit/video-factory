"""The TikTok plugin against a fake TikTok server on 127.0.0.1: call order, headers, chunking, post_info fields,
error mapping (unaudited app), token refresh with rotation. No request leaves this machine."""
import http.server
import json
import threading
import time
from pathlib import Path

import pytest

from vfactory.core.ledger import Ledger, SpendGuard
from vfactory.core.util import write_json
from vfactory.providers.base import Ctx
from vfactory.providers.tiktok import MIN_CHUNK, TikTokError, TikTokPublish, chunk_plan, pkce_pair


class Fake:
    def __init__(self):
        self.calls, self.chunks = [], []
        self.init_error = None
        self.private_account = False

    def handler(self):
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                fake.calls.append((self.path, dict(self.headers), raw))
                ok = {"code": "ok", "message": "", "log_id": "L1"}
                if self.path == "/v2/oauth/token/":
                    return self._json(200, {"access_token": "AT2", "refresh_token": "RT2", "expires_in": 7200,
                                            "refresh_expires_in": 15552000, "open_id": "u1", "scope": "video.publish"})
                if self.headers.get("Authorization") not in ("Bearer AT1", "Bearer AT2"):
                    return self._json(401, {"error": {"code": "access_token_invalid", "message": "bad", "log_id": "L"}})
                if self.path == "/v2/post/publish/creator_info/query/":
                    opts = ["FOLLOWER_OF_CREATOR", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"] if fake.private_account else \
                        ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"]
                    return self._json(200, {"data": {"creator_nickname": "Mèo Cam", "creator_username": "meocam.kechuyen",
                                                     "creator_avatar_url": "", "privacy_level_options": opts,
                                                     "comment_disabled": False, "duet_disabled": True, "stitch_disabled": True,
                                                     "max_video_post_duration_sec": 600}, "error": ok})
                if self.path == "/v2/post/publish/video/init/":
                    if fake.init_error:
                        return self._json(403, {"error": {"code": fake.init_error, "message": "nope", "log_id": "L9"}})
                    host = self.headers.get("Host")
                    return self._json(200, {"data": {"publish_id": "v_pub_1", "upload_url": f"http://{host}/upload?k=1"}, "error": ok})
                if self.path == "/v2/post/publish/status/fetch/":
                    return self._json(200, {"data": {"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [7712345678901234567]},
                                            "error": ok})
                self._json(404, {"error": {"code": "not_found"}})

            def do_PUT(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                data = self.rfile.read(n)
                fake.chunks.append((self.headers.get("Content-Range"), self.headers.get("Content-Type"), len(data)))
                total = int(self.headers["Content-Range"].split("/")[1])
                last = int(self.headers["Content-Range"].split("-")[1].split("/")[0])
                self.send_response(201 if last == total - 1 else 206)
                self.send_header("Content-Length", "0")
                self.end_headers()

        return H


@pytest.fixture
def fake_tiktok(tmp_path):
    fake = Fake()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), fake.handler())
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    fake.base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield fake
    srv.shutdown()


def provider(tmp_path, fake, token_age_s=0) -> TikTokPublish:
    led = Ledger(tmp_path / "l.jsonl")
    ctx = Ctx(led, SpendGuard(led), secrets_dir=tmp_path / "secrets")
    p = TikTokPublish(ctx, {"api_base": fake.base, "account": "t", "client_key": "ck", "client_secret": "cs"})
    now = time.time()
    write_json(p.token_file, {"access_token": "AT1", "refresh_token": "RT1", "access_expires_at": now + 7200 - token_age_s,
                              "refresh_expires_at": now + 86400 * 100})
    return p


def test_chunk_plan_follows_media_transfer_guide():
    assert chunk_plan(1000) == (1000, 1, [(0, 999)])
    size, chunk = 50_000_123, 10_000_000
    cs, n, ranges = chunk_plan(size, chunk)
    assert (cs, n) == (chunk, 5) and ranges[-1] == (40_000_000, 50_000_122)
    cs, n, ranges = chunk_plan(MIN_CHUNK + 10, 1)  # chunk is raised to the 5 MB minimum
    assert cs == MIN_CHUNK and n == 1 and ranges == [(0, MIN_CHUNK + 9)]


def test_pkce_is_hex_sha256():
    import hashlib

    v, c = pkce_pair()
    assert 43 <= len(v) <= 128 and c == hashlib.sha256(v.encode()).hexdigest()


def test_post_flow(tmp_path, fake_tiktok):
    p = provider(tmp_path, fake_tiktok)
    p.settings["chunk_size"] = MIN_CHUNK  # 2 x 5 MiB + 123 bytes -> 2 chunks, the last one takes the trailing bytes
    acc = p.account()
    assert acc["nickname"] == "Mèo Cam" and "PUBLIC_TO_EVERYONE" in acc["privacy_options"]
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\0" * (MIN_CHUNK * 2 + 123))
    r = p.post(video, caption="Tập 5 #phong302", privacy="SELF_ONLY", cover_ms=500,
               labels={"aigc": True, "brand_organic": True}, interactions={"comment": True, "duet": False, "stitch": False})
    assert r["publish_id"] == "v_pub_1"
    init = [c for c in fake_tiktok.calls if c[0] == "/v2/post/publish/video/init/"][0]
    body = json.loads(init[2])
    assert init[1]["Content-Type"].startswith("application/json")
    pi = body["post_info"]
    assert pi["is_aigc"] is True and pi["brand_organic_toggle"] is True and pi["brand_content_toggle"] is False
    assert pi["privacy_level"] == "SELF_ONLY" and pi["disable_duet"] is True and pi["disable_comment"] is False
    assert pi["video_cover_timestamp_ms"] == 500
    si = body["source_info"]
    assert si["source"] == "FILE_UPLOAD" and si["video_size"] == video.stat().st_size and si["total_chunk_count"] == len(fake_tiktok.chunks)
    assert si["total_chunk_count"] == 2
    assert fake_tiktok.chunks[0][0] == f"bytes 0-{si['chunk_size'] - 1}/{si['video_size']}"
    assert fake_tiktok.chunks[-1][0].endswith(f"-{si['video_size'] - 1}/{si['video_size']}")
    assert all(c[1] == "video/mp4" for c in fake_tiktok.chunks)
    st = p.status("v_pub_1")
    assert st["status"] == "PUBLISH_COMPLETE" and st["post_ids"] == ["7712345678901234567"]
    assert p.post_url(acc, st["post_ids"][0]) == "https://www.tiktok.com/@meocam.kechuyen/video/7712345678901234567"


def test_unaudited_error_is_explained_and_not_retried(tmp_path, fake_tiktok):
    fake_tiktok.init_error = "unaudited_client_can_only_post_to_private_accounts"
    p = provider(tmp_path, fake_tiktok)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\0" * 1000)
    with pytest.raises(TikTokError) as e:
        p.post(video, caption="x", privacy="PUBLIC_TO_EVERYONE", cover_ms=0, labels={"aigc": True}, interactions={})
    assert "audit" in str(e.value)
    assert len([c for c in fake_tiktok.calls if c[0].endswith("/video/init/")]) == 1  # no blind re-init
    assert fake_tiktok.chunks == []


def test_expired_access_token_is_refreshed_and_rotated(tmp_path, fake_tiktok):
    p = provider(tmp_path, fake_tiktok, token_age_s=7200)
    p.account()
    tok = json.loads(Path(p.token_file).read_text())
    assert tok["access_token"] == "AT2" and tok["refresh_token"] == "RT2"
    form = [c for c in fake_tiktok.calls if c[0] == "/v2/oauth/token/"][0][2].decode()
    assert "grant_type=refresh_token" in form and "refresh_token=RT1" in form
    assert oct(Path(p.token_file).stat().st_mode & 0o777) == "0o600"
