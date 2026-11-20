"""Full-screen cards drawn with Pillow. A pack maps its card names to a renderer:

    "cards": {"so_meo": {"renderer": "ledger", "footer": "Mèo Cam ghi lại giùm"}, "end": {"renderer": "end"}}

Built-in renderers: `ledger` (title + rows of label/value/colour, inline or "stacked") and `end` (big title, lines,
last line in a pill). A pack can add its own in packs/<channel>/cards.py:

    from vfactory.render.cards import card_renderer
    @card_renderer("poster")
    def poster(look, shot, conf): ...  # return a PIL RGB image of look.W x look.H

Ported from phong302-pipeline/p302/overlays.py card_so_meo/card_end (Phòng 302's "Sổ Mèo" is `ledger`).
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from PIL import Image, ImageDraw

from ..text.timing import nfc
from .overlays import Look, text_block, wrap

RENDERERS: dict = {}


def card_renderer(name: str):
    def deco(fn):
        RENDERERS[name] = fn
        return fn
    return deco


def load_pack_cards(pack_dir: Path) -> None:
    f = Path(pack_dir) / "cards.py"
    if f.exists():
        spec = importlib.util.spec_from_file_location(f"vf_cards_{Path(pack_dir).name}", f)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)


def render(look: Look, shot: dict, cards_cfg: dict) -> Image.Image:
    conf = cards_cfg.get(shot["card"]) or {}
    name = conf.get("renderer", shot["card"])
    if name not in RENDERERS:
        raise SystemExit(f"shot {shot['id']}: không có kiểu thẻ `{name}` (có: {', '.join(RENDERERS)}).")
    return RENDERERS[name](look, shot, conf)


@card_renderer("ledger")
def ledger(look: Look, shot: dict, conf: dict) -> Image.Image:
    title, rows = shot.get("card_title", ""), shot.get("card_rows", [])
    stacked = shot.get("card_style") == "stacked"
    W, H = look.W, look.H
    bg = look.color(conf.get("background", "cream"))
    stripe = look.color(conf.get("stripe", "orange"))
    title_color = look.color(conf.get("title_color", "violet"))
    footer = conf.get("footer", "")
    im = Image.new("RGBA", (W, H), bg)
    dr = ImageDraw.Draw(im)
    dr.rectangle([90, 0, 104, H], fill=stripe[:3] + (160,))
    if stacked:
        t = text_block([nfc(title)], look.font("number", 92), title_color, 0, None)
        im.alpha_composite(t, ((W - t.width) // 2, 320))
        fl = look.font("small", 44)
        fv = look.font("number", 60)
        y = 560
        for label, value, color in rows:
            lab = text_block([nfc(label)], fl, look.ink[:3] + (170,), 0, None)
            im.alpha_composite(lab, (160, y))
            y += lab.height + 10
            for ln in wrap(nfc(value), fv, 800):
                v = text_block([ln], fv, look.color(color), 0, None)
                im.alpha_composite(v, (160, y))
                y += v.height + 4
            y += 26
            dr.line([(140, y), (W - 120, y)], fill=(16, 16, 22, 40), width=3)
            y += 40
        if footer:
            s = text_block([footer], look.font("caption", 40), look.ink[:3] + (150,), 0, None)
            im.alpha_composite(s, (160, max(y + 30, 1500)))
        return im.convert("RGB")
    t = text_block([nfc(title)], look.font("number", 92), title_color, 0, None)
    im.alpha_composite(t, ((W - t.width) // 2, 300))
    fa = look.font("number", 62)
    y = 560
    for label, amount, color in rows:
        l, _, r, _ = dr.textbbox((0, 0), nfc(amount), font=fa)
        amount_x = W - 140 - (r - l)
        size = 54
        f_lab = look.font("caption", size)
        while size > 30 and 160 + dr.textbbox((0, 0), nfc(label), font=f_lab)[2] > amount_x - 28:
            size -= 4
            f_lab = look.font("caption", size)
        dr.text((160, y + (54 - size) // 2), nfc(label), font=f_lab, fill=look.color(color) if color == "red" else look.ink)
        dr.text((amount_x, y - 4), nfc(amount), font=fa, fill=look.color(color))
        dr.line([(140, y + 104), (W - 120, y + 104)], fill=(16, 16, 22, 40), width=3)
        y += 150
    if footer:
        s = text_block([footer], look.font("caption", 40), look.ink[:3] + (150,), 0, None)
        im.alpha_composite(s, (160, 1500))
    return im.convert("RGB")


@card_renderer("end")
def end(look: Look, shot: dict, conf: dict) -> Image.Image:
    title, lines = shot.get("card_title", ""), shot.get("card_lines", [])
    W, H = look.W, look.H
    im = Image.new("RGBA", (W, H), look.color(conf.get("background", look.d.get("accent", "violet"))))
    t = text_block([nfc(title)], look.font("number", 150), look.color(conf.get("title_color", "cream")), 0, None)
    im.alpha_composite(t, ((W - t.width) // 2, 640))
    fl = look.font("caption", 52)
    y = 860
    for i, ln in enumerate(lines):
        if i == len(lines) - 1:
            txt = text_block([nfc(ln)], look.font("label", 50), look.ink, 0, None)
            box = Image.new("RGBA", (txt.width + 70, txt.height + 36), (0, 0, 0, 0))
            ImageDraw.Draw(box).rounded_rectangle([0, 0, box.width - 1, box.height - 1], radius=36,
                                                  fill=look.color(conf.get("pill", "orange")))
            box.alpha_composite(txt, (35, 18))
            im.alpha_composite(box, ((W - box.width) // 2, y + 40))
        else:
            txt = text_block([nfc(ln)], fl, look.color(conf.get("text_color", "cream")), 0, None)
            im.alpha_composite(txt, ((W - txt.width) // 2, y))
            y += txt.height + 34
    return im.convert("RGB")
