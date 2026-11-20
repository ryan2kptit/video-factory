"""On-screen text drawn with Pillow (the Homebrew ffmpeg here has no libass/drawtext).

Ported from phong302-pipeline/p302/overlays.py. Sizes and positions now come from the pack's `look.layout`
(defaults = Phòng 302's values: 1080x1920, header at y 92, tag at y 245, captions ending at y 1590 above
TikTok's bottom UI, pop-ups centred at y 720), colours from `look.colors`, fonts from packs/<channel>/fonts/.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from ..text.timing import nfc


def hex2rgb(h: str, a: int = 255):
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)


class Look:
    def __init__(self, look: dict, fonts_dir: Path):
        self.d = look
        self.W, self.H = int(look["width"]), int(look["height"])
        self.fps = int(look["fps"])
        self.L = look["layout"]
        self.fonts_dir = Path(fonts_dir)
        self.colors = {k: hex2rgb(v) for k, v in look["colors"].items()}
        self.white = self.colors.get("white", (255, 255, 255, 255))
        self.ink = self.colors.get("ink", (16, 16, 22, 255))

    def color(self, name: str):
        if name and name.startswith("#"):
            return hex2rgb(name)
        return self.colors.get(name) or self.colors.get(self.d.get("accent", "violet")) or self.ink

    def font(self, role: str, size: int) -> ImageFont.FreeTypeFont:
        name = self.d["fonts"].get(role, role)
        return _font(str(self.fonts_dir / name), size)


@lru_cache(maxsize=128)
def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
    if not os.path.exists(path):
        raise SystemExit(f"Không thấy font {path}. Đặt file font vào packs/<kênh>/fonts/ (xem look.fonts trong pack.json).")
    return ImageFont.truetype(path, size)


def _bbox(draw, text, f, stroke=0):
    return draw.textbbox((0, 0), text, font=f, stroke_width=stroke)


def wrap(text: str, f, max_w: int, stroke: int = 0) -> list[str]:
    d = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        l, _, r, _ = _bbox(d, trial, f, stroke)
        if r - l <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


FALLBACK_FONTS = ["/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/Library/Fonts/Arial Unicode.ttf",
                  "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"]


@lru_cache(maxsize=16)
def _cmap(path: str) -> frozenset:
    try:
        from fontTools.ttLib import TTFont

        return frozenset(TTFont(path, fontNumber=0).getBestCmap().keys())
    except Exception:
        return frozenset()


@lru_cache(maxsize=1)
def _fallback_path() -> str | None:
    return next((p for p in FALLBACK_FONTS if os.path.exists(p)), None)


def _runs(text: str, f) -> list[tuple[str, ImageFont.FreeTypeFont]]:
    """Characters missing from the pack font (e.g. "→") use a system fallback font."""
    cm = _cmap(f.path)
    fb = _fallback_path()
    if not cm or not fb:
        return [(text, f)]
    fbf = ImageFont.truetype(fb, f.size)
    runs: list[list] = []
    for ch in text:
        use = f if (ord(ch) in cm or ch.isspace()) else fbf
        if runs and runs[-1][1] is use:
            runs[-1][0] += ch
        else:
            runs.append([ch, use])
    return [(t, fo) for t, fo in runs]


def text_block(lines, f, fill, stroke, stroke_fill, spacing=10):
    d = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    asc, desc = f.getmetrics()
    lh = asc + desc + 2 * stroke
    widths = [sum(d.textlength(t, font=fo) for t, fo in _runs(ln, f)) + 2 * stroke for ln in lines]
    w = int(max(widths)) + 4
    h = lh * len(lines) + spacing * (len(lines) - 1)
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    y = 0
    for ln, lw in zip(lines, widths):
        x = (w - lw) / 2 + stroke
        for t, fo in _runs(ln, f):
            dr.text((x, y + stroke + asc), t, font=fo, fill=fill, stroke_width=stroke, stroke_fill=stroke_fill, anchor="ls")
            x += dr.textlength(t, font=fo)
        y += lh + spacing
    return im


def shadow(im: Image.Image, blur: int, alpha: int, dy: int = 8) -> Image.Image:
    pad = blur * 2 + abs(dy)
    out = Image.new("RGBA", (im.width + 2 * pad, im.height + 2 * pad), (0, 0, 0, 0))
    a = im.split()[3].point(lambda v: v * alpha // 255)
    sh = Image.new("RGBA", im.size, (16, 16, 22, 255))
    sh.putalpha(a)
    out.alpha_composite(sh, (pad, pad + dy))
    out = out.filter(ImageFilter.GaussianBlur(blur))
    out.alpha_composite(im, (pad, pad))
    return out


def caption(look: Look, text: str):
    L = look.L
    f = look.font("caption", L["caption_size"])
    lines = wrap(nfc(text), f, L["caption_width"], stroke=L["caption_stroke"])
    im = text_block(lines, f, look.white, L["caption_stroke"], look.ink, spacing=4)
    return im, ((look.W - im.width) // 2, L["caption_bottom"] - im.height)


def tag(look: Look, text: str):
    L = look.L
    f = look.font("label", L["tag_size"])
    lines = wrap(nfc(text), f, L["tag_width"])
    txt = text_block(lines, f, look.white, 0, None, spacing=6)
    pad_x, pad_y = 34, 20
    box = Image.new("RGBA", (txt.width + 2 * pad_x, txt.height + 2 * pad_y), (0, 0, 0, 0))
    ImageDraw.Draw(box).rounded_rectangle([0, 0, box.width - 1, box.height - 1], radius=30, fill=look.color(L["tag_color"]))
    box.alpha_composite(txt, (pad_x, pad_y))
    sh = shadow(box, 10, 70)
    return sh, ((look.W - sh.width) // 2, L["tag_y"])


def popup(look: Look, text: str, color: str, slot: int = 0, scale: float = 1.0, bubble: bool = False):
    L = look.L
    size = L["popup_size"]
    maxw = L["popup_width"]
    f = look.font("number", size)
    d = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    while size > 60:
        l, _, r, _ = _bbox(d, nfc(text), f, 10)
        if r - l <= maxw:
            break
        size -= 6
        f = look.font("number", size)
    lines = [nfc(text)]
    l, _, r, _ = _bbox(d, lines[0], f, 10)
    if r - l > maxw:  # still too wide at the smallest size: wrap onto two lines
        t = lines[0]
        if ": " in t:
            cut = t.index(": ") + 1
        else:
            spaces = [i for i, ch in enumerate(t) if ch == " "] or [len(t)]
            cut = min(spaces, key=lambda i: abs(i - len(t) / 2))
        lines = [t[:cut].strip(), t[cut:].strip()]
        size = int(L["popup_size"] * 92 / 104)
        f = look.font("number", size)
        while size > 48 and max(_bbox(d, ln, f, 10)[2] - _bbox(d, ln, f, 10)[0] for ln in lines) > maxw:
            size -= 6
            f = look.font("number", size)
    im = text_block(lines, f, look.color(color), 10, look.white)
    if bubble:
        pad = 60
        b = Image.new("RGBA", (im.width + 2 * pad, im.height + 2 * pad + 90), (0, 0, 0, 0))
        dr = ImageDraw.Draw(b)
        dr.ellipse([0, 0, b.width - 1, im.height + 2 * pad], fill=(255, 255, 255, 240), outline=look.ink, width=6)
        cx = b.width // 2 - 60
        for r_, dy in ((26, 30), (16, 70)):
            y0 = im.height + 2 * pad - 10 + dy
            dr.ellipse([cx - r_, y0 - r_, cx + r_, y0 + r_], fill=(255, 255, 255, 240), outline=look.ink, width=5)
            cx -= 40
        b.alpha_composite(im, (pad, pad))
        im = b
    im = shadow(im, 12, 90)
    if abs(scale - 1.0) > 1e-3:
        im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.LANCZOS)
    cy = L["popup_center_y"] + slot * L["popup_slot_gap"]
    return im, ((look.W - im.width) // 2, cy - im.height // 2)


def header(look: Look, text: str):
    L = look.L
    f = look.font("label", L["header_size"])
    txt = text_block([nfc(text)], f, look.ink, 0, None)
    pad_x, pad_y = 26, 12
    box = Image.new("RGBA", (txt.width + 2 * pad_x, txt.height + 2 * pad_y), (0, 0, 0, 0))
    ImageDraw.Draw(box).rounded_rectangle([0, 0, box.width - 1, box.height - 1], radius=24,
                                          fill=look.color(L["header_bg"])[:3] + (232,))
    box.alpha_composite(txt, (pad_x, pad_y))
    return box, ((look.W - box.width) // 2, L["header_y"])


def compose(look: Look, layers) -> Image.Image:
    canvas = Image.new("RGBA", (look.W, look.H), (0, 0, 0, 0))
    for im, (x, y) in layers:
        canvas.alpha_composite(im, (max(0, x), max(0, y)))
    return canvas


def contact_sheet(items: list[tuple[Path, str]], font_path: Path | None, cols: int = 4, thumb_h: int = 520,
                  out: Path | None = None) -> Image.Image:
    """Grid of images with labels, for the review gates."""
    f = ImageFont.truetype(str(font_path), 22) if font_path and Path(font_path).exists() else ImageFont.load_default()
    thumbs = []
    for p, label in items:
        im = Image.open(p).convert("RGB")
        cw = int(thumb_h * 9 / 16) + 20
        im.thumbnail((cw, thumb_h))
        cell = Image.new("RGB", (cw, thumb_h + 70), (255, 244, 227))
        cell.paste(im, ((cell.width - im.width) // 2, 0))
        d = ImageDraw.Draw(cell)
        yy = thumb_h + 6
        for ln in wrap(label, f, cell.width - 10)[:2]:
            d.text((6, yy), ln, font=f, fill=(16, 16, 22))
            yy += 28
        thumbs.append(cell)
    if not thumbs:
        return Image.new("RGB", (10, 10))
    cw = max(t.width for t in thumbs)
    ch = max(t.height for t in thumbs)
    rows = (len(thumbs) + cols - 1) // cols
    sheet = Image.new("RGB", (cw * min(cols, len(thumbs)) + 10, ch * rows + 10), (255, 255, 255))
    for i, t in enumerate(thumbs):
        sheet.paste(t, (5 + (i % cols) * cw, 5 + (i // cols) * ch))
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out, quality=88)
    return sheet
