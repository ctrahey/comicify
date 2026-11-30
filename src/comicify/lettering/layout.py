"""The dialogue letterer: one panel's letters placed from the dialogue model (code, free).

Ported from the spike (`exp_dialogue.place_dialogue` and friends, E15/E15b/E17):

- lines stack top-down in reading order; a reply steps to its speaker's side and down,
  overlapping the previous tier, or shares the row; a same-speaker continuation sits
  below with a visible connector; balloons never overlap;
- balanced wrapping (a ~3.4:1 text block, which an oval holds snugly);
- breathing room: GUTTER to the border, AIR between speakers, SAME_GAP between linked
  balloons;
- one tail per chain, on the balloon nearest the speaker; tail styles (wedge, curved,
  lightning for a device voice, bubbles for thought, edge-clipped for off-panel);
- device voices get their own balloon and, when a tail to the real device would be
  misleading, a floating device badge (`apply_surrogates`);
- captions sit in the upper-left corner inside the border; sound effects are placed
  clear of faces and letters and kept inside the panel.

Everything is in panel pixels (origin top-left) at the page's 1080p reference size.
Text is measured with reference lettering (`REF_*`); the final letters use the look's
families at the same size, so the planned boxes hold.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np

from ..fonts import REGISTRY
from ..models.dialogue import Conversation, Participant, Utterance
from ..models.lettering import Letter, PlannedFace
from ..models.shotlist import Panel, TextKind
from ..render import text as tx

# Reference lettering, px at 1080p (the spike's sizes × 1.08). The layout's boxes are
# authoritative: the final letters are set at these sizes in the look's families.
REF_DIALOGUE = ("Comic Neue", 700, 27.0)
REF_CAPTION = ("Comic Neue", 700, 24.0)
REF_SFX = ("Bangers", 400)
K = REF_DIALOGUE[2] / 25  # spike constants were tuned at a 25 px dialogue font

GUTTER = 24  # balloon to panel border
AIR = 22  # between balloons of different speakers
SAME_GAP = 30  # between linked balloons of one speaker (the connector shows)
CAPTION_INSET = 10
SURROGATE_NEAR = 80  # px: device tail tip this close to the holder's own tail tip → badge
SURROGATE_FAR = 360  # px: a device tail longer than this can't point convincingly → badge
SFX_PAD = 10
EAR_DEVICES = ("ear", "head", "bud")  # device words that mean "worn on the head"
SFX_SIZE = {1: 0.85, 2: 1.0, 3: 1.2}
# Keep-clear above a planned head, in head radii (the box below it is one radius). The
# model draws heads larger and higher than the mannequin's (E13: 1.5–4×, 10–34% higher;
# Phase 1: the hare's ears and 1/3-height head landed under the first balloon).
HEAD_UP = 1.8


@dataclass(frozen=True)
class Rect:
    w: float
    h: float


def _font(spec, uppercase: bool = True) -> tx.Font:
    family, weight, size = spec
    return tx.Font(REGISTRY.resolve(family, weight), size, uppercase)


def dialogue_font() -> tx.Font:
    return _font(REF_DIALOGUE)


def caption_font() -> tx.Font:
    return _font(REF_CAPTION)


@lru_cache(maxsize=4096)
def measure(text: str, maxw: float) -> tuple[tuple[str, ...], float, float]:
    """Wrapped lines and the balloon box (w, h) that holds them."""
    f = dialogue_font()
    lines = tx.wrap(text, f, maxw)
    tw = max((f.width(line) for line in lines), default=0.0)
    th = f.size * 1.12 * len(lines)
    return tuple(lines), tw * 1.34 + f.size * 1.7, th * 1.45 + f.size * 1.2


@lru_cache(maxsize=4096)
def balanced_width(text: str) -> float:
    f = dialogue_font()
    total = f.width(f.prepare(text))
    return max((total * f.size * 1.12 * 3.4) ** .5, f.size * 6.5)


@lru_cache(maxsize=512)
def caption_box(text: str, maxw: float) -> tuple[tuple[str, ...], float, float]:
    f = caption_font()
    lines = tx.wrap(text, f, maxw)
    cw = max((f.width(line) for line in lines), default=0.0) + f.size
    return tuple(lines), cw, f.size * 1.15 * len(lines) + f.size * .5


@lru_cache(maxsize=1024)
def sfx_extent(text: str, px: int) -> tuple[float, float, float, float]:
    """The SFX glyph box relative to its center (Bangers, with its stroke)."""
    from PIL import ImageFont
    font = ImageFont.truetype(str(REGISTRY.resolve(*REF_SFX).path), px)
    stroke = max(3, px // 12)
    return font.getbbox(text.upper(), anchor="mm", stroke_width=stroke)


def sfx_box(text: str, cx: float, cy: float, px: int) -> list[float]:
    a, b, c, d = sfx_extent(text, int(px))
    return [cx + a, cy + b, cx + c, cy + d]


# --- geometry helpers ---------------------------------------------------------------------


def inter(a, b) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def edge_dist(b, p) -> float:
    dx = max(b[0] - p[0], 0, p[0] - b[2])
    dy = max(b[1] - p[1], 0, p[1] - b[3])
    return math.hypot(dx, dy)


def center(b) -> tuple[float, float]:
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


# --- placement ------------------------------------------------------------------------------


@dataclass
class PanelSpeech:
    """What the letterer needs about one panel, independent of the camera."""

    panel: Panel
    utterances: list[Utterance]
    conversation: Conversation | None
    device_worn: dict[str, bool] = field(default_factory=dict)  # prop id → worn on the head

    def part(self, who: str) -> Participant | None:
        return self.conversation.participant(who) if self.conversation else None

    def side(self, who: str) -> str:
        p = self.part(who)
        return p.side if p else "left"


def place(sp: PanelSpeech, rect: Rect, faces: list[PlannedFace],
          heads: dict[str, tuple[float, float]], hands: dict[str, tuple[float, float]],
          wrap: float = .40, step: float = .62, anchor: str | None = None,
          beside_caption: bool = True) -> list[Letter]:
    """Every letter of the panel, in reading order. `anchor` ("left"/"right"): with one voice
    in the panel, put the stack at that edge instead of over the speaker (E17)."""
    w = rect.w
    out: list[Letter] = []
    cap_h = 0.0
    for i, t in sorted(enumerate(sp.panel.text), key=lambda it: it[1].order):
        if TextKind(t.kind) != TextKind.CAPTION:
            continue
        lines, cw, chh = caption_box(t.text, w * .45)
        y0 = CAPTION_INSET + cap_h
        out.append(Letter(id=f"t{i}", kind="caption", text_index=i, text=t.text,
                          delivery="caption", lines=list(lines),
                          box=[CAPTION_INSET, y0, CAPTION_INSET + cw, y0 + chh]))
        cap_h += chh + CAPTION_INSET
    us = sp.utterances
    sides = {sp.side(u.speaker) for u in us}
    top = GUTTER + (0 if beside_caption else cap_h)
    prev: Letter | None = None
    for u in us:
        side = sp.side(u.speaker)
        maxw = min(w * (wrap if len(sides) > 1 else wrap + .15), 380 * K,
                   balanced_width(u.text))
        lines, bw, bh = measure(u.text, maxw)
        bw, bh = min(bw, w - 2 * GUTTER), bh
        if len(sides) == 1 and anchor in ("left", "right"):
            x0 = GUTTER + w * .03 if anchor == "left" else w - GUTTER - w * .03 - bw
        elif len(sides) == 1 and heads.get(_aim_who(sp, u.speaker)):
            hx = heads[_aim_who(sp, u.speaker)][0]
            cx = min(max(hx, GUTTER + bw / 2), w - GUTTER - bw / 2)
            x0 = cx - bw / 2
        elif side == "left":
            x0 = GUTTER + w * .03
        else:
            x0 = w - GUTTER - w * .03 - bw
        if prev is None:
            t = top
        elif prev.speaker == u.speaker:
            t = prev.box[3] + SAME_GAP
        else:  # the other speaker answers: step down, overlapping the previous tier
            t = prev.box[1] + (prev.box[3] - prev.box[1]) * step
            if not (x0 + bw < prev.box[0] - AIR or x0 > prev.box[2] + AIR):
                t = prev.box[3] + AIR
        placed = [L.box for L in out]
        moved = True
        while moved:  # never overlap a balloon or caption already placed: slide down
            moved = False
            for o in placed:
                if x0 < o[2] + AIR and x0 + bw > o[0] - AIR and t < o[3] + AIR \
                        and t + bh > o[1] - AIR:
                    t = o[3] + (SAME_GAP if prev and prev.speaker == u.speaker else AIR)
                    moved = True
        L = Letter(id=u.id, kind="balloon", text_index=u.text_index, text=u.text,
                   speaker=u.speaker, delivery=u.delivery, side=side, source=str(u.source),
                   box=[x0, t, x0 + bw, t + bh], lines=list(lines), links_to=u.links_to)
        out.append(L)
        prev = L

    assign_tails(out, lambda L, _: planned_target(sp, L, rect, faces, heads, hands))
    apply_surrogates(out, sp, rect, [(f.cx, f.cy, f.r) for f in faces])
    for i, t in sorted(enumerate(sp.panel.text), key=lambda it: it[1].order):
        if TextKind(t.kind) == TextKind.SFX:
            out.append(fit_sfx(place_sfx(i, t.text, t.intensity, rect, faces, out), rect))
    return out


def _aim_who(sp: PanelSpeech, speaker: str) -> str:
    """Who a speaker's tail points at: the holder of a device voice, else the speaker."""
    p = sp.part(speaker)
    return (p.worn_by or speaker) if p else speaker


def planned_target(sp: PanelSpeech, L: Letter, rect: Rect, faces: list[PlannedFace],
                   heads, hands) -> tuple[float, float] | None:
    w, h = rect.w, rect.h
    p = sp.part(L.speaker or "")
    t = None
    if p is not None and p.voice == "device":
        holder = p.worn_by
        worn = sp.device_worn.get(p.via or "", False)
        if holder and worn and holder in heads:
            hx, hy = heads[holder]
            r = next((f.r for f in faces if f.who == holder), 30)
            t = (hx + (r * .9 if L.side == "right" else -r * .9), hy - r * .1)
        elif holder and holder in hands:
            t = hands[holder]
        elif holder and holder in heads:
            t = heads[holder]
    else:
        t = heads.get(L.speaker or "")
    if t is None and L.source == "off-panel":
        return (w + 40 if L.side == "right" else -40, L.box[3] + 40)
    if t is None:
        return None
    return (min(max(t[0], 14), w - 14), min(max(t[1], 14), h - 14))


def chains(letters: list[Letter]) -> list[list[Letter]]:
    by_id = {L.id: L for L in letters if L.kind == "balloon"}
    pointed = {L.links_to for L in by_id.values() if L.links_to}
    out = []
    for L in by_id.values():
        if L.id in pointed:
            continue  # not a chain head
        c = [L]
        while c[-1].links_to in by_id:
            c.append(by_id[c[-1].links_to])
        out.append(c)
    return out


def assign_tails(letters: list[Letter], target, aimed: bool = False) -> list[Letter]:
    """Each chain gets exactly one tail, on the balloon whose edge is nearest its target.
    `target(first_balloon_of_chain, planned)` may fall back to the chain's planned aim."""
    for c in chains(letters):
        planned = next((m.tail_to for m in c if m.tail_to), None)
        tgt = target(c[0], planned)
        for L in c:
            L.tail_to = None
            L.aimed = False
            L.tail_style = None
            L.tail_why = None
        if tgt is None:
            continue
        best = min(c, key=lambda L: edge_dist(L.box, tgt))
        best.tail_to = [float(tgt[0]), float(tgt[1])]
        best.aimed = aimed
    return letters


def spill(letters: list[Letter], rect: Rect) -> float:
    """Balloon area outside the panel less a small gutter. Captions sit inside the border by
    design and are left out (E17: counting them made every captioned panel spill)."""
    g = GUTTER / 2
    o = 0.0
    for L in letters:
        if L.kind != "balloon":
            continue
        b = L.box
        bw, bh = b[2] - b[0], b[3] - b[1]
        o += bw * bh - inter(b, (g, g, rect.w - g, rect.h - g))
    return o


def keep_clear(f: PlannedFace) -> tuple[float, float, float, float]:
    if f.box is not None:  # a device the letters keep off (Phase 4 screen inserts)
        return tuple(f.box)
    return (f.cx - f.r, f.cy - f.r * HEAD_UP, f.cx + f.r, f.cy + f.r)


def planned_overlap(letters: list[Letter], faces: list[PlannedFace]) -> float:
    o = 0.0
    for L in letters:
        for f in faces:
            o += inter(L.box, keep_clear(f))
    return o


def order_ok(letters: list[Letter]) -> bool:
    """Reading order survives: each balloon starts no higher than the previous one, a balloon
    on the same row sits to its right, and linked balloons still stack (a connector runs
    between them)."""
    sp = [L for L in letters if L.kind == "balloon"]
    for a, b in zip(sp, sp[1:]):
        if b.box[1] < a.box[1] - 5:
            return False
        same_row = abs(b.box[1] - a.box[1]) < .5 * min(a.box[3] - a.box[1], b.box[3] - b.box[1])
        if same_row and (b.box[0] + b.box[2]) < (a.box[0] + a.box[2]):
            return False
    by = {L.id: L for L in sp}
    for L in sp:
        n = by.get(L.links_to)
        if n:
            ov = min(L.box[2], n.box[2]) - max(L.box[0], n.box[0])
            if ov < .4 * min(L.box[2] - L.box[0], n.box[2] - n.box[0]):
                return False
            if n.box[1] < L.box[3]:
                return False
    return True


# --- device badges ------------------------------------------------------------------------


def first_face_hit(p0, p1, face_boxes, shrink=.15, steps=60):
    """Walk the straight path from balloon to tip; the point just before it first enters a
    face box (shrunk a little), or None if it never does."""
    shr = [(a + (c - a) * shrink, b + (d - b) * shrink, c - (c - a) * shrink, d - (d - b) * shrink)
           for a, b, c, d in face_boxes]
    shr = [f for f in shr if not (f[0] <= p0[0] <= f[2] and f[1] <= p0[1] <= f[3])]
    prev = p0
    for k in range(1, steps + 1):
        t = k / steps
        q = (p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t)
        if any(a <= q[0] <= c and b <= q[1] <= d for a, b, c, d in shr):
            return prev if k > 1 else None
        prev = q
    return None


def apply_surrogates(letters: list[Letter], sp: PanelSpeech, rect: Rect, faces=(),
                     face_boxes: dict | None = None, dev_boxes: dict | None = None,
                     unseen: set[str] = frozenset()) -> None:
    """A device voice gets a floating device badge instead of a tail to the real device when
    that tail would (a) land near its holder's own tail tip, (b) cross the holder's face,
    (c) be too long to read, or (d) point at a device the art doesn't clearly show."""
    tips = {L.speaker: L.tail_to for L in letters if L.kind == "balloon" and L.tail_to}
    for L in letters:
        L.surrogate = None
        L.surrogate_why = []
        p = sp.part(L.speaker or "")
        if L.kind != "balloon" or not L.tail_to or p is None or p.voice != "device":
            continue
        mine = tips.get(p.worn_by) if p.worn_by != L.speaker else None
        start = center(L.box)
        near = bool(mine) and math.dist(mine, L.tail_to) < SURROGATE_NEAR
        far = edge_dist(L.box, L.tail_to) > SURROGATE_FAR
        crosses = bool(face_boxes) and first_face_hit(
            start, L.tail_to, list(face_boxes.values())) is not None
        d = (dev_boxes or {}).get(p.via or "")
        hidden = L.id in unseen or (dev_boxes is not None and (
            d is None or min(d[2] - d[0], d[3] - d[1]) < 16))
        why = [k for k, v in (("near", near), ("far", far), ("crosses-face", crosses),
                              ("device-unseen", hidden)) if v]
        if why:
            L.surrogate = list(surrogate_spot(L, L.tail_to, rect, letters, faces))
            L.surrogate_why = why


def surrogate_spot(L: Letter, toward, rect: Rect, letters: list[Letter], faces=(),
                   r: float = 32) -> tuple[float, float, float]:
    """Where the badge floats: off the balloon toward the holder, inside the panel, clear of
    every letter and face."""
    b = L.box
    bx, by = center(b)
    rx, ry = (b[2] - b[0]) / 2, (b[3] - b[1]) / 2
    want = math.atan2(toward[1] - by, toward[0] - bx)
    others = [M.box for M in letters]
    best = None
    for da in np.radians(np.arange(-150, 151, 15)):
        a = want + da
        for gap in (r * 1.6, r * 2.4, r * 3.4):
            ea = math.atan2(math.sin(a) / ry, math.cos(a) / rx)
            ex, ey = bx + rx * math.cos(ea), by + ry * math.sin(ea)
            cx, cy = ex + math.cos(a) * gap, ey + math.sin(a) * gap
            if not (r + 10 <= cx <= rect.w - r - 10 and r + 10 <= cy <= rect.h - r - 10):
                continue
            clash = sum(max(0, r + 8 - edge_dist(o, (cx, cy))) for o in others)
            clash += sum(max(0, r + fr - math.dist((cx, cy), (fx, fy))) for fx, fy, fr in faces)
            cost = clash * 50 + abs(da) * 40 + gap * .3
            if best is None or cost < best[0]:
                best = (cost, (float(cx), float(cy), r))
    return best[1] if best else (bx, b[3] + r + 10, r)


# --- sound effects ------------------------------------------------------------------------


def _sfx_letter(i: int, text: str, cx: float, cy: float, px: int) -> Letter:
    return Letter(id=f"t{i}", kind="sfx", text_index=i, text=text, delivery="sfx",
                  box=sfx_box(text, cx, cy, px), size_px=float(px))


def place_sfx(i: int, text: str, intensity: int, rect: Rect, faces: list[PlannedFace],
              taken: list[Letter]) -> Letter:
    """The nearest spot in the panel's upper 60% clear of faces and letters (E14)."""
    w, h = rect.w, rect.h
    px = int(min(w, h) * .16 * SFX_SIZE.get(intensity, 1.0))
    boxes = [L.box for L in taken]
    fb = [keep_clear(f) for f in faces]
    x0, y0 = w * .7, h * .3
    best = None
    for fy in np.linspace(.12, .6, 9):
        for fx in np.linspace(.2, .8, 13):
            cx, cy = w * fx, h * fy
            b = sfx_box(text, cx, cy, px)
            cost = (sum(inter(b, f) for f in fb) * 50 + sum(inter(b, t) for t in boxes) * 50
                    + abs(cx - x0) + abs(cy - y0))
            if best is None or cost < best[0]:
                best = (cost, cx, cy)
    return _sfx_letter(i, text, best[1], best[2], px)


def fit_sfx(L: Letter, rect: Rect) -> Letter:
    """A sound effect stays inside its panel (E17: TAK TAK TAK crossed the gutter): shrink it
    to the width less the gutters, then pull it inside."""
    px = int(L.size_px or 40)
    cx, cy = center(L.box)
    while px > 24:
        b = sfx_box(L.text, cx, cy, px)
        if b[2] - b[0] <= rect.w - 2 * GUTTER:
            break
        px = int(px * .9)
    b = sfx_box(L.text, cx, cy, px)
    cx += max(0, GUTTER - b[0]) - max(0, b[2] - (rect.w - GUTTER))
    cy += max(0, GUTTER - b[1]) - max(0, b[3] - (rect.h - GUTTER))
    return L.model_copy(update={"box": sfx_box(L.text, cx, cy, px), "size_px": float(px)})


def move_sfx(L: Letter, cx: float, cy: float) -> Letter:
    return L.model_copy(update={"box": sfx_box(L.text, cx, cy, int(L.size_px or 40))})


# --- tails ----------------------------------------------------------------------------------


def tail_style(L: Letter, d: float, bh: float) -> str:
    """Lightning for a voice in a device, a bubble trail for thoughts, a curved sweep when the
    speaker is far, a straight wedge when near (or an override decided after the art)."""
    if L.tail_style:
        return L.tail_style
    if L.surrogate:
        return "lightning-short"
    if L.delivery == "device":
        return "lightning"
    if L.delivery == "thought":
        return "bubbles"
    return "curved" if d > bh * 1.3 else "wedge"


def tail_geometry(L: Letter, scale: float = 1.0):
    """The tail of a balloon as (style, points): a polygon, or for 'bubbles' circles
    (cx, cy, r). None if it has no tail. `scale` shrinks the balloon about its center."""
    if not L.tail_to:
        return None
    b = scaled_box(L.box, scale)
    to = tuple(L.tail_to)
    if L.surrogate:  # stop at the badge's rim
        sx, sy, sr = L.surrogate
        bx_, by_ = center(b)
        dd = max(math.hypot(sx - bx_, sy - by_), 1)
        to = (sx - (sx - bx_) / dd * sr * .9, sy - (sy - by_) / dd * sr * .9)
    st = tail_style(L, edge_dist(b, to), b[3] - b[1])
    return st, _tail(b, to, st, scale, L.aimed)


def scaled_box(b, scale: float) -> list[float]:
    if scale == 1.0:
        return list(b)
    cx, cy = center(b)
    hw, hh = (b[2] - b[0]) / 2 * scale, (b[3] - b[1]) / 2 * scale
    return [cx - hw, cy - hh, cx + hw, cy + hh]


def _tail(b, to, style: str, scale: float, exact: bool = False):
    cx, cy = center(b)
    rx, ry = (b[2] - b[0]) / 2, (b[3] - b[1]) / 2
    tx, ty = to
    a = math.atan2((ty - cy) / ry, (tx - cx) / rx)  # direction in the ellipse's own space
    ex, ey = cx + rx * math.cos(a) * .9, cy + ry * math.sin(a) * .9  # just inside the edge
    d = math.hypot(tx - ex, ty - ey)
    ux, uy = (tx - ex) / max(d, 1), (ty - ey) / max(d, 1)
    nx, ny = -uy, ux
    if style == "lightning-short":
        ln = d
    elif exact:  # reach the speaker (a capped tail ended on the hare's back, live run p7),
        ln = max(d, 34 * scale)  # but always show a stub when they're right beside us
    else:
        ln = min(max(d * .75, 24 * scale), 120 * scale)
    w0 = 12 * scale
    if style == "wedge":
        return [(ex + nx * w0, ey + ny * w0), (ex + ux * ln, ey + uy * ln),
                (ex - nx * w0, ey - ny * w0)]
    if style == "bubbles":
        return [(ex + ux * ln * t, ey + uy * ln * t, (9 - 5 * t) * scale) for t in (.25, .55, .85)]
    if style == "curved":  # a quadratic sweep, bowing away from the balloon's center line
        bend = .22 * ln * (1 if (tx - cx) * (ey - cy) - (ty - cy) * (ex - cx) > 0 else -1)
        mx, my = ex + ux * ln * .5 + nx * bend, ey + uy * ln * .5 + ny * bend
        px, py = ex + ux * ln, ey + uy * ln
        left, right = [], []
        n = 14
        for k in range(n + 1):
            t = k / n
            qx = (1 - t) ** 2 * ex + 2 * (1 - t) * t * mx + t * t * px
            qy = (1 - t) ** 2 * ey + 2 * (1 - t) * t * my + t * t * py
            dx = 2 * (1 - t) * (mx - ex) + 2 * t * (px - mx)
            dy = 2 * (1 - t) * (my - ey) + 2 * t * (py - my)
            dl = max(math.hypot(dx, dy), 1e-6)
            hw = w0 * (1 - t) ** 1.2 + .6
            left.append((qx - dy / dl * hw, qy + dx / dl * hw))
            right.append((qx + dy / dl * hw, qy - dx / dl * hw))
        return left + right[::-1]
    # lightning: a zigzag centerline (more zigs when longer), thickened and tapering
    zigs = 2 if ln < 160 * scale else 4
    cl = [(0, 0)] + [((k + .5) / (zigs + 1), 1 if k % 2 == 0 else -1)
                     for k in range(zigs)] + [(1, 0)]
    left, right = [], []
    for t, side in cl:
        px = ex + ux * ln * t + nx * side * 10 * scale
        py = ey + uy * ln * t + ny * side * 10 * scale
        hw = w0 * (1 - t) + 1
        left.append((px + nx * hw, py + ny * hw))
        right.append((px - nx * hw, py - ny * hw))
    return left + right[::-1]


def connector(L: Letter, nxt: Letter, scale: float = 1.0) -> list[float]:
    """The band joining one speaker's linked balloons, down the speaker's outer edge so it
    passes around a balloon between them."""
    b, n = scaled_box(L.box, scale), scaled_box(nxt.box, scale)
    if L.side == "left":
        cx = max(b[0], n[0]) + min(b[2] - b[0], n[2] - n[0]) * .22
    else:
        cx = min(b[2], n[2]) - min(b[2] - b[0], n[2] - n[0]) * .22
    return [cx - 7 * scale, (b[1] + b[3]) / 2, cx + 7 * scale, (n[1] + n[3]) / 2]
