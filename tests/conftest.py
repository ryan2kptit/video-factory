"""Shared fixtures. Every test runs with VF_RUNS in a temp folder, so tests never touch runs/ or the real packs'
generated files, and never call a paid API (mock providers, fake TikTok server)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]


LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


@pytest.fixture(autouse=True)
def isolated_runs(tmp_path, monkeypatch):
    """Tests never spend money. Three locks (2026-11-20: one test once reached xAI through the factory's .env and
    spent $0.24): no keys in the environment, .env loading off, and any HTTP request to a non-local host fails."""
    import requests

    from vfactory.providers import elevenlabs, xai

    monkeypatch.setenv("VF_RUNS", str(tmp_path / "runs"))
    monkeypatch.setenv("VF_NO_DOTENV", "1")
    for k in ("XAI_API_KEY", "ELEVENLABS_API_KEY", "TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(xai._Client, "_session", None)
    monkeypatch.setattr(elevenlabs._Client, "_session", None)
    orig = requests.sessions.Session.request

    def local_only(self, method, url, *a, **kw):
        host = urlparse(url).hostname
        if host not in LOCAL_HOSTS:
            raise AssertionError(f"test tried to reach {host} ({method} {url[:60]}): blocked, tests must not call real APIs")
        return orig(self, method, url, *a, **kw)

    monkeypatch.setattr(requests.sessions.Session, "request", local_only)
    yield


@pytest.fixture
def minipack(tmp_path) -> Path:
    """A copy of packs/_template with a sine-tone mock voice (fast, no macOS `say`) and the mock publisher."""
    dst = tmp_path / "packs" / "mini"
    shutil.copytree(ROOT / "packs" / "_template", dst)
    pj = dst / "pack.json"
    cfg = json.loads(pj.read_text(encoding="utf-8"))
    cfg["id"] = "mini"
    cfg["voice"]["tts"]["sine"] = True
    cfg["publish"]["provider"] = "mock"
    pj.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return dst


def write_episode(pack: Path, slug: str, data: dict) -> Path:
    p = pack / "episodes" / f"{slug}.json"
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return p
