"""Vector letters for layout-first lettering: the lettered layout (or the post-art check's
final letters) drawn in the look's colors and families.

The geometry is `lettering.shapes` (the same primitives the lettered input and the
geometric face test rasterize); this module only turns it into scene nodes. Balloons,
connectors and tails are drawn ink-then-paper so linked balloons merge into one outline.
Text is set at the layout's reference size in the look's families, so the planned boxes
hold.
"""

from __future__ import annotations

from ..lettering.layout import REF_CAPTION, REF_DIALOGUE, center
from ..lettering.shapes import STROKE, rrect_radius, shapes
from ..models.composition import LetterPlacement, NBox
from ..models.lettering import Letter
from ..models.shotlist import Panel, TextKind
from ..models.style import TextRole
from . import text as tx
from .geometry import Box
from .lettering import Layers, Letterer
from .scene import Ellipse, Paint, PathNode, Rect
from .theme import Theme


def to_page(letters: list[Letter], box: Box, w: float, h: float) -> list[Letter]:
    """Panel px (layout reference) → page px inside `box`."""
    sx, sy = box.w / w, box.h / h

    def pt(x, y):
        return [box.x + x * sx, box.y + y * sy]

    out = []
    for L in letters:
        b = L.box
        upd = {"box": [*pt(b[0], b[1]), *pt(b[2], b[3])]}
        if L.tail_to:
            upd["tail_to"] = pt(*L.tail_to)
        if L.surrogate:
            upd["surrogate"] = [*pt(L.surrogate[0], L.surrogate[1]), L.surrogate[2] * sx]
        if L.size_px:
            upd["size_px"] = L.size_px * sy
        out.append(L.model_copy(update=upd))
    return out


def draw_letters(letters: list[Letter], panel: Panel, theme: Theme, letterer: Letterer,
                 k: float, out: Layers) -> None:
    """`letters` in page px; `k` = page px per layout px (the page scale)."""
    ink, paper, dev = theme.ink, theme.balloon_fill, theme.device_accent
    stroke = STROKE * k
    for s in shapes(letters):
        color = dev if s.device else ink
        st = Paint(color, color, 2 * stroke)
        fl = Paint(paper)
        g = s.geom
        if s.kind == "ellipse":
            cx, cy, rx, ry = (g[0] + g[2]) / 2, (g[1] + g[3]) / 2, (g[2] - g[0]) / 2, (g[3] - g[1]) / 2
            out.strokes.append(Ellipse(cx, cy, rx, ry, st))
            out.fills.append(Ellipse(cx, cy, rx, ry, fl))
        elif s.kind == "rrect":
            r = rrect_radius(g)
            out.strokes.append(Rect(g[0], g[1], g[2] - g[0], g[3] - g[1], st, rx=r))
            out.fills.append(Rect(g[0], g[1], g[2] - g[0], g[3] - g[1], fl, rx=r))
        elif s.kind == "band":
            out.strokes.append(Rect(g[0], g[1], g[2] - g[0], g[3] - g[1], st))
            out.fills.append(Rect(g[0], g[1], g[2] - g[0], g[3] - g[1], fl))
        elif s.kind == "bubbles":
            for cx, cy, r in g:
                out.strokes.append(Ellipse(cx, cy, r, r, st))
                out.fills.append(Ellipse(cx, cy, r, r, fl))
        else:
            d = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in g) + " Z"
            out.strokes.append(PathNode(d, st))
            out.fills.append(PathNode(d, fl))
    for L in letters:
        if L.kind == "balloon" and L.surrogate:
            _badge(out, *L.surrogate, stroke, dev, paper)
    for L in letters:
        el = panel.text[L.text_index] if L.text_index < len(panel.text) else None
        emphasis = list(el.emphasis) if el else []
        if L.kind == "balloon":
            face = theme.font(TextRole.DIALOGUE).face
            font = tx.Font(face, REF_DIALOGUE[2] * k, theme.font(TextRole.DIALOGUE).uppercase)
            b = L.box
            w, h = (b[2] - b[0]) * .74, (b[3] - b[1]) * .7
            block = tx.rich_fit(L.text, font, letterer._bold(font), emphasis, w, h, min_scale=.7)
            cx, cy = center(b)
            out.texts += block.place(cx, cy - block.height / 2, ink)
        elif L.kind == "caption":
            b = L.box
            out.fills.append(Rect(b[0], b[1], b[2] - b[0], b[3] - b[1],
                                  Paint(theme.caption_fill, ink, 2 * k)))
            cf = theme.font(TextRole.CAPTION)
            font = tx.Font(cf.face, REF_CAPTION[2] * k, cf.uppercase)
            pad = font.size * .5
            block = tx.rich_fit(L.text, font, letterer._bold(font), emphasis,
                                b[2] - b[0] - 2 * pad + font.size * .2, b[3] - b[1], min_scale=.7)
            out.texts += block.place(b[0] + pad, b[1] + (b[3] - b[1] - block.height) / 2, ink,
                                     align="left")
        elif L.kind == "sfx" and el is not None:
            b = L.box
            lp = LetterPlacement(text=L.text_index, kind=TextKind.SFX,
                                 box=NBox(x=0, y=0, w=1, h=1))
            letterer._sfx(el, lp, Box(b[0], b[1], b[2] - b[0], b[3] - b[1]), out)


def _badge(out: Layers, cx: float, cy: float, r: float, stroke: float, ink: str, paper: str):
    """A floating stand-in for the device: a round badge, a device and its signal arcs."""
    out.strokes.append(Ellipse(cx, cy, r, r, Paint(paper, ink, 2 * stroke)))
    out.fills.append(Ellipse(cx, cy, r, r, Paint(paper)))
    s = r / 26
    out.texts.append(Rect(cx - 12 * s, cy - 8 * s, 16 * s, 16 * s, Paint("#222222"), rx=4 * s))
    out.texts.append(Ellipse(cx - 4 * s, cy, 2.5 * s, 2.5 * s, Paint("#3fd0e0")))
    for rr in (9, 14):
        x0, y0 = cx + 6 * s + rr * s * .766, cy - rr * s * .643
        x1, y1 = x0, cy + rr * s * .643
        out.texts.append(PathNode(f"M{x0:.1f},{y0:.1f} A{rr * s:.1f},{rr * s:.1f} 0 0 1 "
                                  f"{x1:.1f},{y1:.1f}", Paint(stroke=ink, width=2.2 * s)))
