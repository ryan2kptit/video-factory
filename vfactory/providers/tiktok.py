"""TikTok publish plugin: official Content Posting API, Direct Post, FILE_UPLOAD.

Checked against developers.tiktok.com on 2026-11-20 (Direct Post reference updated 2026-10-27, creator info
2026-10-27, media transfer guide, status fetch, Login Kit for Desktop, token management 2026-11-05):

  POST /v2/post/publish/creator_info/query/   who will receive the post, allowed privacy levels (20/min)
  POST /v2/post/publish/video/init/           post_info + source_info(FILE_UPLOAD) -> publish_id, upload_url (6/min)
  PUT  <upload_url>                           sequential chunks, Content-Range "bytes a-b/total"; 206, last 201
  POST /v2/post/publish/status/fetch/         PROCESSING_UPLOAD | PUBLISH_COMPLETE | FAILED (30/min)

Chunks: 5 MB..64 MB each, the last may be up to 128 MB; total_chunk_count = floor(size / chunk_size); a file
under 5 MB goes in one chunk. post_info.title max 2200 UTF-16 units. `is_aigc` labels AI-generated content.

NOT confirmed (the token reference pages answered HTTP 403 to our fetch): the token endpoint and its form fields.
This plugin uses POST https://open.tiktokapis.com/v2/oauth/token/ with client_key, client_secret, code,
grant_type, redirect_uri, code_verifier (and grant_type=refresh_token for refresh). Check on the first real login.

Rules TikTok enforces (Content Sharing Guidelines), mirrored by the factory's review page:
  - an unaudited app can only post SELF_ONLY, and only to accounts that are private at posting time
    (error unaudited_client_can_only_post_to_private_accounts), at most 5 users per 24 h;
  - privacy is picked by the person from creator_info's privacy_level_options, no default;
  - consent declaration before the post button; caption editable; nothing is sent before consent.

Tokens: access token 2 h, refresh token 180 days, and each refresh returns a new refresh token (the old one stops
working), so the token file is rewritten on every refresh. Stored in <factory>/.secrets/ (gitignored, mode 600).
The client secret lives in .env on this machine only; do not publish this factory with a filled .env.
"""
from __future__ import annotations

import hashlib
import http.server
import json
import math
import os
import secrets as pysecrets
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

import requests

from ..core.util import FACTORY_ROOT, load_env, read_json, write_json
from .base import PublishProvider
from .registry import register

API_BASE = "https://open.tiktokapis.com"
AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
SCOPES = "user.info.basic,video.publish"
MIN_CHUNK = 5 * 1024 * 1024
DEFAULT_CHUNK = 10_000_000
MAX_CHUNK = 64 * 1000 * 1000
TITLE_MAX_UTF16 = 2200

HINTS = {
    "unaudited_client_can_only_post_to_private_accounts":
        "App TikTok của bạn chưa qua audit: chỉ đăng được bài riêng tư (SELF_ONLY) lên tài khoản đang để riêng tư. "
        "Nộp audit ở developers.tiktok.com, hoặc thử với một tài khoản riêng tư.",
    "privacy_level_option_mismatch": "Quyền riêng tư đã chọn không nằm trong danh sách TikTok cho phép với tài khoản này.",
    "spam_risk_too_many_posts": "Tài khoản đã chạm giới hạn số bài mỗi ngày (khoảng 15 bài). Đăng lại vào ngày mai.",
    "spam_risk_user_banned_from_posting": "TikTok đang chặn tài khoản này đăng bài. Đừng thử lại tự động.",
    "reached_active_user_cap": "App đã chạm giới hạn số người đăng trong 24 giờ.",
    "access_token_invalid": "Phiên đăng nhập TikTok hết hạn hoặc bị thu hồi. Chạy `vf publish login <kênh>` để đăng nhập lại.",
    "scope_not_authorized": "Tài khoản chưa cấp quyền video.publish cho app. Chạy `vf publish login <kênh>` lại.",
    "rate_limit_exceeded": "Gọi TikTok quá nhanh. Thử lại sau một phút.",
}


class TikTokError(RuntimeError):
    def __init__(self, code: str, message: str = "", http_status: int = 0, log_id: str = ""):
        self.code, self.message, self.http_status, self.log_id = code, message, http_status, log_id
        hint = HINTS.get(code, "")
        super().__init__(f"TikTok {http_status} {code}: {message}" + (f"\n  → {hint}" if hint else "") +
                         (f"\n  log_id {log_id}" if log_id else ""))


def pkce_pair() -> tuple[str, str]:
    """Desktop Login Kit: code_challenge is the HEX sha256 of the verifier (not RFC 7636 base64url)."""
    verifier = pysecrets.token_urlsafe(72)[:96]  # 43..128 chars from [A-Za-z0-9-_]
    return verifier, hashlib.sha256(verifier.encode("ascii")).hexdigest()


def chunk_plan(size: int, chunk: int = DEFAULT_CHUNK) -> tuple[int, int, list[tuple[int, int]]]:
    """(chunk_size, total_chunk_count, [(first_byte, last_byte)]) per the media transfer guide."""
    if size <= 0:
        raise ValueError("empty video")
    if size < MIN_CHUNK:
        return size, 1, [(0, size - 1)]
    chunk = max(MIN_CHUNK, min(chunk, MAX_CHUNK))
    count = max(1, size // chunk)
    ranges = [(i * chunk, (i + 1) * chunk - 1) for i in range(count - 1)]
    ranges.append(((count - 1) * chunk, size - 1))  # the last chunk takes the trailing bytes
    return chunk, count, ranges


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


@register("publish", "tiktok")
class TikTokPublish(PublishProvider):
    info = {"platform": "tiktok", "api": "Content Posting API (Direct Post, FILE_UPLOAD)",
            "audit_needed_for_public": True, "title_max_utf16": TITLE_MAX_UTF16, "free": True}

    # ------------------------------------------------------------ settings
    @property
    def api_base(self) -> str:
        return self.settings.get("api_base", API_BASE).rstrip("/")

    @property
    def account_name(self) -> str:
        return self.settings.get("account", "default")

    @property
    def token_file(self) -> Path:
        d = self.ctx.secrets_dir or (FACTORY_ROOT / ".secrets")
        return Path(d) / f"tiktok_{self.account_name}.json"

    def _client_creds(self) -> tuple[str, str]:
        load_env()
        ck = self.settings.get("client_key") or os.environ.get("TIKTOK_CLIENT_KEY", "").strip()
        cs = self.settings.get("client_secret") or os.environ.get("TIKTOK_CLIENT_SECRET", "").strip()
        if not ck or not cs:
            raise SystemExit("Thiếu TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET trong .env. Tạo app ở developers.tiktok.com, "
                             "bật Content Posting API (Direct Post) và Login Kit for Desktop, rồi điền vào .env.")
        return ck, cs

    # --------------------------------------------------------------- tokens
    def _save_tokens(self, d: dict) -> dict:
        now = time.time()
        tok = {"access_token": d["access_token"], "refresh_token": d.get("refresh_token"), "open_id": d.get("open_id"),
               "scope": d.get("scope"), "access_expires_at": now + float(d.get("expires_in", 7200)),
               "refresh_expires_at": now + float(d.get("refresh_expires_in", 180 * 86400)), "saved_at": now}
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        write_json(self.token_file, tok)
        os.chmod(self.token_file, 0o600)
        return tok

    def _token_request(self, form: dict) -> dict:
        ck, cs = self._client_creds()
        r = requests.post(self.settings.get("token_url", f"{self.api_base}/v2/oauth/token/"),
                          data={"client_key": ck, "client_secret": cs, **form},
                          headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=(15, 60))
        try:
            d = r.json()
        except ValueError:
            raise TikTokError("bad_token_response", r.text[:300], r.status_code)
        if r.status_code >= 400 or "access_token" not in d:
            raise TikTokError(d.get("error", "token_error"), d.get("error_description", str(d)[:300]), r.status_code,
                              d.get("log_id", ""))
        return d

    def access_token(self) -> str:
        if not self.token_file.exists():
            raise SystemExit(f"Chưa đăng nhập TikTok cho tài khoản `{self.account_name}`. Chạy `vf publish login <kênh>`.")
        tok = read_json(self.token_file)
        if time.time() < tok["access_expires_at"] - 300:
            return tok["access_token"]
        if not tok.get("refresh_token") or time.time() > tok.get("refresh_expires_at", 0):
            raise SystemExit("Phiên TikTok đã hết hạn (refresh token quá 180 ngày). Chạy `vf publish login <kênh>` lại.")
        d = self._token_request({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
        return self._save_tokens({**tok, **d})["access_token"]

    def login(self, open_browser: bool = True, timeout: float = 300) -> dict:
        """Desktop OAuth with PKCE: opens TikTok's consent page, catches the redirect on 127.0.0.1, swaps the code."""
        ck, _ = self._client_creds()
        redirect = self.settings.get("redirect_uri", "http://127.0.0.1:3455/callback/")
        u = urllib.parse.urlparse(redirect)
        verifier, challenge = pkce_pair()
        state = pysecrets.token_urlsafe(24)
        url = AUTH_URL + "?" + urllib.parse.urlencode({
            "client_key": ck, "scope": self.settings.get("scopes", SCOPES), "response_type": "code",
            "redirect_uri": redirect, "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
        got: dict = {}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
                got.update(q)
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                ok = "code" in q and q.get("state") == state
                self.wfile.write(("<h2>Đã nhận đăng nhập TikTok. Quay lại cửa sổ dòng lệnh.</h2>" if ok
                                  else "<h2>Đăng nhập không thành công.</h2>").encode("utf-8"))

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer((u.hostname, u.port), H)
        th = threading.Thread(target=srv.handle_request, daemon=True)
        th.start()
        print(f"Mở trang đăng nhập TikTok (nếu trình duyệt không tự mở, copy link này):\n{url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        th.join(timeout)
        srv.server_close()
        if not got:
            raise SystemExit("Không nhận được phản hồi đăng nhập trong 5 phút.")
        if got.get("state") != state:
            raise SystemExit("State không khớp: bỏ qua phản hồi này (chống giả mạo).")
        if "error" in got:
            raise SystemExit(f"TikTok từ chối đăng nhập: {got.get('error')} {got.get('error_description', '')}")
        d = self._token_request({"grant_type": "authorization_code", "code": got["code"], "redirect_uri": redirect,
                                 "code_verifier": verifier})
        tok = self._save_tokens(d)
        return {"ok": True, "open_id": tok.get("open_id"), "scope": tok.get("scope") or got.get("scopes")}

    # ------------------------------------------------------------------ api
    def _api(self, path: str, body: dict | None = None, retries: int = 3) -> dict:
        last = None
        for attempt in range(retries):
            r = requests.post(self.api_base + path, json=body or {}, timeout=(15, 60),
                              headers={"Authorization": f"Bearer {self.access_token()}",
                                       "Content-Type": "application/json; charset=UTF-8"})
            try:
                d = r.json()
            except ValueError:
                d = {"error": {"code": "bad_response", "message": r.text[:300]}}
            err = d.get("error") or {}
            code = err.get("code", "ok")
            if r.status_code < 400 and code == "ok":
                return d.get("data") or {}
            last = TikTokError(code, err.get("message", ""), r.status_code, err.get("log_id") or err.get("logid", ""))
            if r.status_code == 429 or r.status_code >= 500 or code == "internal_error":
                time.sleep(min(30, 2 ** (attempt + 1)))
                continue
            raise last
        raise last

    def account(self) -> dict:
        d = self._api("/v2/post/publish/creator_info/query/")
        return {"nickname": d.get("creator_nickname", ""), "username": d.get("creator_username", ""),
                "avatar_url": d.get("creator_avatar_url", ""), "privacy_options": d.get("privacy_level_options", []),
                "comment_disabled": bool(d.get("comment_disabled")), "duet_disabled": bool(d.get("duet_disabled")),
                "stitch_disabled": bool(d.get("stitch_disabled")),
                "max_duration_s": d.get("max_video_post_duration_sec"), "can_post": True, "reason": ""}

    def post(self, video, *, caption, privacy, cover_ms, labels, interactions, tag=""):
        video = Path(video)
        size = video.stat().st_size
        if utf16_len(caption) > TITLE_MAX_UTF16:
            raise SystemExit(f"Caption dài {utf16_len(caption)} ký tự (UTF-16), TikTok cho tối đa {TITLE_MAX_UTF16}.")
        chunk, count, ranges = chunk_plan(size, int(self.settings.get("chunk_size", DEFAULT_CHUNK)))
        body = {"post_info": {"title": caption, "privacy_level": privacy,
                              "disable_comment": not interactions.get("comment", True),
                              "disable_duet": not interactions.get("duet", False),
                              "disable_stitch": not interactions.get("stitch", False),
                              "video_cover_timestamp_ms": int(cover_ms),
                              "brand_content_toggle": bool(labels.get("brand_content")),
                              "brand_organic_toggle": bool(labels.get("brand_organic")),
                              "is_aigc": bool(labels.get("aigc"))},
                "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk,
                                "total_chunk_count": count}}
        d = self._api("/v2/post/publish/video/init/", body, retries=1)  # never re-init blindly: it could double-post
        pid, upload_url = d["publish_id"], d["upload_url"]
        with open(video, "rb") as f:
            for i, (a, b) in enumerate(ranges):
                f.seek(a)
                data = f.read(b - a + 1)
                for attempt in range(3):
                    r = requests.put(upload_url, data=data, timeout=(15, 300),
                                     headers={"Content-Type": "video/mp4", "Content-Length": str(len(data)),
                                              "Content-Range": f"bytes {a}-{b}/{size}"})
                    if r.status_code in (200, 201, 206):
                        break
                    if r.status_code >= 500:
                        time.sleep(2 ** (attempt + 1))
                        continue
                    raise TikTokError(f"upload_http_{r.status_code}", r.text[:300], r.status_code)
                else:
                    raise TikTokError("upload_failed", f"chunk {i + 1}/{count} failed 3 times", r.status_code)
        self.ctx.ledger.add("publish", "tiktok", 0.0, "api", publish_id=pid, bytes=size, chunks=count, tag=tag)
        return {"publish_id": pid}

    def status(self, publish_id: str) -> dict:
        d = self._api("/v2/post/publish/status/fetch/", {"publish_id": publish_id})
        st = d.get("status", "")
        norm = {"PROCESSING_UPLOAD": "PROCESSING", "PROCESSING_DOWNLOAD": "PROCESSING"}.get(st, st)
        return {"status": norm, "raw_status": st, "fail_reason": d.get("fail_reason"),
                "post_ids": [str(x) for x in (d.get("publicaly_available_post_id") or [])]}

    def post_url(self, account: dict, post_id: str) -> str:
        user = account.get("username")
        return f"https://www.tiktok.com/@{user}/video/{post_id}" if user and post_id else ""
