"""Letter geometry as primitives, and their raster form.

One source of geometry serves three consumers, so they can't disagree:

- the lettered input image (`draw`, letters at 88%: the render's image 1),
- the geometric face test (`mask`: our final lettering rasterized exactly),
- the vector letters on the page (`render/dialogue.py` turns the same shapes into SVG).

Balloons, connectors and tails are drawn twice, ink then paper, so one speaker's linked
balloons merge into one outlined shape the way hand lettering does (E15).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ..fonts import REGISTRY
from ..models.lettering import Letter
from .layout import (
    REF_CAPTION, REF_DIALOGUE, REF_SFX, center, connector, scaled_box, tail_geometry,
)

STROKE = 3.0
INK, PAPER, DEVICE_INK, CAPTION_FILL, SFX_FILL = (
    "#111111", "#ffffff", "#0f6e7d", "#ffe066", "#ffd23f")


@dataclass(frozen=True)
class Shape:
    kind: str  # ellipse | rrect | band | poly | bubbles
    geom: tuple
    device: bool = False  # inked in the device color


def shapes(letters: list[Letter], scale: float = 1.0) -> list[Shape]:
    """Balloons, connectors and tails, in drawing order."""
    by_id = {L.id: L for L in letters if L.kind == "balloon"}
    out: list[Shape] = []
    for L in by_id.values():
        dev = L.delivery == "device"
        b = scaled_box(L.box, scale)
        if L.links_to and L.links_to in by_id:
            out.append(Shape("band", tuple(connector(L, by_id[L.links_to], scale)), dev))
        tg = tail_geometry(L, scale)
        if tg:
            style, pts = tg
            out.append(Shape("bubbles" if style == "bubbles" else "poly",
                             tuple(tuple(p) for p in pts), dev))
        out.append(Shape("rrect" if dev else "ellipse", tuple(b), dev))
    return out


def rrect_radius(b) -> float:
    return (b[3] - b[1]) * .32


_FONTS: dict = {}


def _pil_font(family: str, weight: int, px: float) -> ImageFont.FreeTypeFont:
    key = (family, weight, round(px, 2))
    if key not in _FONTS:
        _FONTS[key] = ImageFont.truetype(str(REGISTRY.resolve(family, weight).path),
                                                  max(1, round(px)))
    return _FONTS[key]


def _xf(k: float, ox: float, oy: float):
    return lambda x, y: (ox + x * k, oy + y * k)


def draw(im: Image.Image, letters: list[Letter], scale: float = 1.0, k: float = 1.0,
         offset: tuple[float, float] = (0.0, 0.0), text: bool = True,
         stroke: float = STROKE) -> None:
    """Draw letters onto `im` (panel px × k, shifted by offset); `scale` shrinks each letter
    about its own center (the 88% input)."""
    dr = ImageDraw.Draw(im)
    P = _xf(k, *offset)

    def bx(b, e=0.0):
        (x0, y0), (x1, y1) = P(b[0], b[1]), P(b[2], b[3])
        return [x0 - e, y0 - e, x1 + e, y1 + e]

    sh = shapes(letters, scale)
    for pass_ in ("ink", "paper"):
        for s in sh:
            e = stroke * k if pass_ == "ink" else 0
            fill = (DEVICE_INK if s.device else INK) if pass_ == "ink" else PAPER
            if s.kind == "ellipse":
                dr.ellipse(bx(s.geom, e), fill=fill)
            elif s.kind == "rrect":
                dr.rounded_rectangle(bx(s.geom, e), radius=rrect_radius(s.geom) * k + e,
                                     fill=fill)
            elif s.kind == "band":
                b = bx(s.geom)
                dr.rectangle([b[0] - e, b[1], b[2] + e, b[3]], fill=fill)
            elif s.kind == "bubbles":
                for cx, cy, r in s.geom:
                    (x, y), rr = P(cx, cy), r * k
                    dr.ellipse([x - rr - e, y - rr - e, x + rr + e, y + rr + e], fill=fill)
            else:
                pts = [P(x, y) for x, y in s.geom]
                dr.polygon(pts, fill=fill)
                if pass_ == "ink":
                    dr.line(pts + [pts[0]], fill=fill, width=max(1, round(stroke * 2 * k)),
                            joint="curve")
    for L in letters:
        if L.kind == "balloon" and L.surrogate:
            badge(dr, *P(L.surrogate[0], L.surrogate[1]), L.surrogate[2] * k, stroke * k)
    dfont = _pil_font(REF_DIALOGUE[0], REF_DIALOGUE[1], REF_DIALOGUE[2] * scale * k)
    cfont = _pil_font(REF_CAPTION[0], REF_CAPTION[1], REF_CAPTION[2] * scale * k)
    for L in letters:
        if L.kind == "balloon" and text:
            cx, cy = P(*center(L.box))
            lh = dfont.size * 1.12
            yy = cy - lh * len(L.lines) / 2
            for line in L.lines:
                dr.text((cx, yy), line, font=dfont, fill=INK, anchor="ma")
                yy += lh
        elif L.kind == "caption":
            b = bx(scaled_box(L.box, scale))
            dr.rectangle(b, fill=CAPTION_FILL, outline=INK, width=max(1, round(2 * k)))
            if text:
                for i, line in enumerate(L.lines):
                    dr.text((b[0] + cfont.size * .5, b[1] + cfont.size * .25 + i * cfont.size
                             * 1.15), line, font=cfont, fill=INK)
        elif L.kind == "sfx":
            px = (L.size_px or 40) * scale * k
            f = _pil_font(REF_SFX[0], REF_SFX[1], px)
            dr.text(P(*center(L.box)), L.text.upper(), font=f, fill=SFX_FILL,
                    stroke_width=max(3, round(px) // 12), stroke_fill=INK, anchor="mm")


def badge(dr: ImageDraw.ImageDraw, cx: float, cy: float, r: float, stroke: float = 3.0):
    """A floating stand-in for the device: a round badge with a device and its signal arcs."""
    dr.ellipse([cx - r - stroke, cy - r - stroke, cx + r + stroke, cy + r + stroke],
               fill=DEVICE_INK)
    dr.ellipse([cx - r, cy - r, cx + r, cy + r], fill=PAPER)
    s = r / 26
    dr.rounded_rectangle([cx - 12 * s, cy - 8 * s, cx + 4 * s, cy + 8 * s], radius=4 * s,
                         fill="#222222")
    dr.ellipse([cx - 6.5 * s, cy - 2.5 * s, cx - 1.5 * s, cy + 2.5 * s], fill="#3fd0e0")
    for rr in (9, 14):
        dr.arc([cx + 6 * s - rr * s, cy - rr * s, cx + 6 * s + rr * s, cy + rr * s], -40, 40,
               fill=DEVICE_INK, width=max(2, round(2.2 * s)))


def mask(letters: list[Letter], w: float, h: float) -> np.ndarray:
    """Boolean panel-px mask of everything our final lettering covers: balloons, tails,
    connectors, badges, captions and SFX glyphs, exactly as drawn."""
    im = Image.new("L", (max(1, math.ceil(w)), max(1, math.ceil(h))), 0)
    _mask_draw(im, letters)
    return np.asarray(im) > 0


def _mask_draw(im: Image.Image, letters: list[Letter]) -> None:
    rgb = Image.new("RGB", im.size, (1, 2, 3))
    draw(rgb, letters, text=False)  # shapes, badges, caption boxes and SFX glyphs
    m = (np.asarray(rgb) != (1, 2, 3)).any(axis=2)
    im.paste(Image.fromarray((m * 255).astype("uint8")))
