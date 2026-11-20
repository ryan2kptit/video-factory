"""Plugin registry: (capability, name) -> provider class.

Built-in plugins live in vfactory/providers/. Extra plugins are plain .py files in <factory>/plugins/ or
packs/<channel>/plugins/; files starting with "_" (templates) are skipped. A plugin registers itself:

    from vfactory.providers.base import VideoProvider
    from vfactory.providers.registry import register

    @register("video", "kling")
    class KlingVideo(VideoProvider): ...
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

from .base import Ctx, Provider

_REG: dict[tuple[str, str], type[Provider]] = {}
_LOADED: set[str] = set()
BUILTIN = ("xai", "elevenlabs", "mock", "replay", "tiktok")
CAPABILITIES = ("tts", "convert", "image", "video", "vision", "stt", "llm", "publish")


def register(capability: str, name: str):
    if capability not in CAPABILITIES:
        raise ValueError(f"unknown capability {capability!r}; one of {CAPABILITIES}")

    def deco(cls):
        cls.capability, cls.name = capability, name
        _REG[(capability, name)] = cls
        return cls
    return deco


def load_builtin() -> None:
    for m in BUILTIN:
        importlib.import_module(f"vfactory.providers.{m}")


def load_plugins(dirs: list[Path]) -> list[str]:
    loaded = []
    for d in dirs:
        d = Path(d)
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.py")):
            if f.name.startswith("_") or str(f) in _LOADED:
                continue
            spec = importlib.util.spec_from_file_location(f"vf_plugin_{f.stem}", f)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
            _LOADED.add(str(f))
            loaded.append(str(f))
    return loaded


def get(capability: str, name: str) -> type[Provider]:
    load_builtin()
    try:
        return _REG[(capability, name)]
    except KeyError:
        have = sorted(n for c, n in _REG if c == capability)
        raise SystemExit(f"Không có plugin `{name}` cho năng lực `{capability}`. Có sẵn: {', '.join(have) or '(không có)'}. "
                         f"Plugin mới đặt trong plugins/ (xem plugins/_mau_video.py).")


def create(capability: str, name: str, ctx: Ctx, settings: dict | None = None) -> Provider:
    return get(capability, name)(ctx, settings)


def available() -> dict[str, list[tuple[str, dict]]]:
    load_builtin()
    out: dict[str, list] = {c: [] for c in CAPABILITIES}
    for (c, n), cls in sorted(_REG.items()):
        out[c].append((n, dict(cls.info)))
    return out
