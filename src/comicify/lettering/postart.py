"""After the art: register it to the layout, then fit our letters to what was drawn.

Balloons stay where the layout put them (the art was composed around them); only:

- **tails** are re-aimed at the speaker as drawn (just outside the face, on the balloon's
  side; a device voice at the device, or a floating badge), stop before any face they'd
  cross, and a curved tail whose own path would cross a face is drawn straight (E15b, E16);
- **sound effects** that touch a drawn screen or face move to the nearest clear spot
  (E16b), on panels with no cast too;
- **faces under lettering** are measured by geometry: our final lettering rasterized
  exactly, against each drawn face box shrunk 15%; over 10% covered fails (E16b);
- a balloon (or linked chain, as a unit) the art put a face under **moves** the least
  distance, up to 15% of the panel, that clears every face, inside the panel, clear of
  other letters, in reading order (E17); otherwise the panel is re-rolled.
"""

from __future__ import annotations

import math

import numpy as np
from PIL import Image

from ..models.lettering import Letter, PlannedFace
from . import shapes
from .layout import (
    AIR, GUTTER, SFX_PAD, PanelSpeech, Rect, apply_surrogates, assign_tails, center, chains,
    connector, edge_dist, first_face_hit, inter, move_sfx, order_ok, tail_geometry, tail_style,
)

FACE_COVER_MAX = 0.10  # research/06-staging.md, E16b: grazes ≤6%, real coverage ≥32%
FACE_SHRINK = 0.15
NUDGE_MAX = 0.15  # of the panel's width/height
NUDGE_GOAL = 0.05  # a move must leave every drawn face at most this much covered
PLAN_FAR = 0.35  # a detected face this far from the plan (panel-normalized) is doubted
AIM_Y = .62  # tails aim at this height of a face box (the lower middle, toward the mouth)
AIM_STOP = .3  # …and stop this fraction of the face's smaller side short of that point
Box = tuple[float, float, float, float]


# --- registration ---------------------------------------------------------------------------


def register(layout_img: Image.Image, art: Image.Image, aspect: float
             ) -> tuple[tuple[float, float, float, float], float]:
    """Choose the crop of `art` whose white balloon shapes best match the layout's (IoU).
    The score is recorded as layout adherence. (exp_lettered.register)"""
    ref_im = layout_img.convert("L")
    im = art.convert("L")
    w0 = 256
    ref = np.array(ref_im.resize((w0, round(w0 * ref_im.height / ref_im.width)))) > 250
    H0 = ref.shape[0]
    AW, AH = im.size
    fw, fh = (AH * aspect, AH) if AW / AH > aspect else (AW, AW / aspect)
    if ref.mean() < 0.01:
        return ((AW - fw) / 2, (AH - fh) / 2, (AW + fw) / 2, (AH + fh) / 2), 0.0
    best = (-1.0, None)
    small = im.resize((w0 * 2, round(w0 * 2 * AH / AW)))
    k = small.width / AW
    for sc in np.linspace(1.0, 1.12, 13):
        ww, wh = fw / sc, fh / sc
        for dx in np.linspace(-0.06, 0.06, 13):
            for dy in np.linspace(-0.06, 0.06, 13):
                x0 = min(max((AW - ww) / 2 + dx * AW, 0), AW - ww)
                y0 = min(max((AH - wh) / 2 + dy * AH, 0), AH - wh)
                crop = small.crop((round(x0 * k), round(y0 * k), round((x0 + ww) * k),
                                   round((y0 + wh) * k)))
                m = np.array(crop.resize((w0, H0))) > 245
                iou = float((m & ref).sum() / max((m | ref).sum(), 1))
                if iou > best[0] + 1e-12:
                    best = (iou, (float(x0), float(y0), float(x0 + ww), float(y0 + wh)))
    return best[1], round(best[0], 4)


def to_panel(box01: Box, window, art_size, rect: Rect) -> Box:
    """A box in 0–1 of the art image → panel px through the registration window."""
    AW, AH = art_size
    x0, y0, x1, y1 = window
    sx, sy = rect.w / (x1 - x0), rect.h / (y1 - y0)
    a, b, c, d = box01
    return ((a * AW - x0) * sx, (b * AH - y0) * sy, (c * AW - x0) * sx, (d * AH - y0) * sy)


def from_plan(f: PlannedFace) -> tuple[float, float]:
    return f.cx, f.cy


def far_from_plan(drawn: dict[str, Box], planned: list[PlannedFace], rect: Rect
                  ) -> list[str]:
    """Characters whose detected face lies far from the 3D plan (E16: one detection was
    confidently on the wrong side of the panel)."""
    plan = {f.who: f for f in planned if not f.stand_in}
    out = []
    for who, b in drawn.items():
        p = plan.get(who)
        if p is None:
            continue
        cx, cy = center(b)
        if math.hypot((cx - p.cx) / rect.w, (cy - p.cy) / rect.h) > PLAN_FAR:
            out.append(who)
    return sorted(out)


def nearer_plan(a: Box, b: Box, p: PlannedFace | None) -> Box:
    if p is None:
        return a
    da = math.dist(center(a), (p.cx, p.cy))
    db = math.dist(center(b), (p.cx, p.cy))
    return a if da <= db else b


# --- tails ----------------------------------------------------------------------------------


def face_aim(box: Box, origin: tuple[float, float]) -> tuple[tuple[float, float],
                                                             tuple[float, float]]:
    """Where a tail to this face ends: aimed at the face's center region (the lower middle
    of the box, toward the mouth), stopping short of it. A detected box often includes ears
    or the back of the head, so its near edge can sit on the body (live run, p7); the
    mouth region doesn't. Returns (tip, aim point)."""
    fx0, fy0, fx1, fy1 = box
    w, h = fx1 - fx0, fy1 - fy0
    aim = ((fx0 + fx1) / 2, fy0 + h * AIM_Y)
    d = math.dist(origin, aim)
    stop = max(16.0, AIM_STOP * min(w, h))
    if d <= stop + 1:
        return aim, aim
    u = ((aim[0] - origin[0]) / d, (aim[1] - origin[1]) / d)
    return (aim[0] - u[0] * stop, aim[1] - u[1] * stop), aim


def crowd_targets(letters: list[Letter], crowds: dict[str, list[Box]], cast_faces: list[Box]
                  ) -> dict[str, dict[str, Box]]:
    """For a group's line: the drawn member face nearest each balloon, not under any balloon and
    clear of the cast's faces (live run, p10: a crowd's tail aimed at the group's planned
    spot ended on the tortoise's raised hand)."""
    out: dict[str, dict[str, Box]] = {}
    balloons = [L.box for L in letters if L.kind == "balloon"]
    for L in letters:
        if L.kind != "balloon" or L.speaker not in crowds:
            continue
        bx, by = center(L.box)
        ok = [b for b in crowds[L.speaker]
              if not any(q[0] <= center(b)[0] <= q[2] and q[1] <= center(b)[1] <= q[3]
                         for q in balloons)
              and not any(inter(b, f) > 0 for f in cast_faces)]
        if ok:
            out.setdefault(L.speaker, {})[L.id] = min(
                ok, key=lambda b: math.dist(center(b), (bx, by)))
    return out


def aim_tails(letters: list[Letter], sp: PanelSpeech, rect: Rect, faces: dict[str, Box],
              devices: dict[str, Box] | None = None,
              crowds: dict[str, list[Box]] | None = None) -> list[Letter]:
    """Re-aim each chain's tail at its speaker as drawn; balloons don't move. `crowds`: a
    group's member faces as drawn (a group's line points at its nearest member)."""
    out = [L.model_copy(deep=True) for L in letters]
    devices = devices or {}
    # a "face" under our own balloon is a misdetection (a photo, a poster): not a target
    boxes = {w: b for w, b in faces.items()
             if not any(L.kind == "balloon" and L.box[0] <= center(b)[0] <= L.box[2]
                        and L.box[1] <= center(b)[1] <= L.box[3] for L in out)}
    members = crowd_targets(out, crowds or {}, list(boxes.values()))
    unseen: set[str] = set()
    own: dict[str, Box] = {}  # balloon id → the face its tail aims into (not a face to avoid)

    def target(L: Letter, planned):
        p = sp.part(L.speaker or "")
        who = (p.worn_by if p and p.worn_by else None) or L.speaker
        if p is not None and p.voice == "device":
            d = devices.get(p.via or "")
            bx, by = center(L.box)
            if d:  # the device as drawn: just outside its box, on the balloon's side
                return (min(max(bx, d[0] - 4), d[2] + 4), min(max(by, d[1] - 4), d[3] + 4))
            unseen.add(L.id)
            if who in boxes and sp.device_worn.get(p.via or "", False):
                f = boxes[who]
                return (f[2] + 6 if bx > (f[0] + f[2]) / 2 else f[0] - 6,
                        f[1] + (f[3] - f[1]) * .45)
            return planned
        box = boxes.get(who) or members.get(who, {}).get(L.id)
        if box is None:
            return planned  # keep the planned aim
        own[L.id] = box
        tip, aim = face_aim(box, center(L.box))
        return outside(L.box, tip, aim)

    def inside(L, planned):
        t = target(L, planned)
        if t is None or L.source == "off-panel":
            return t
        return (min(max(t[0], 14), rect.w - 14), min(max(t[1], 14), rect.h - 14))

    assign_tails(out, inside, aimed=True)
    circles = [(*center(b), max(b[2] - b[0], b[3] - b[1]) / 2) for b in boxes.values()]
    apply_surrogates(out, sp, rect, circles, boxes, devices if devices else None, unseen)
    for L in out:  # a tail must not cross another face: stop it short of the first one
        if L.kind != "balloon" or not L.tail_to or L.surrogate:
            continue
        mine = next((own[m.id] for m in out if m.id in own and _same_chain(out, m, L)), None)
        others = [b for b in boxes.values() if b is not mine]
        hit = first_face_hit(center(L.box), L.tail_to, others)
        if hit is not None and not _inside_ellipse(L.box, hit):
            L.tail_to = [float(hit[0]), float(hit[1])]
    shr = [shrink(b) for b in boxes.values()]
    for L in out:  # a curved tail whose own path crosses a face is drawn straight
        if L.kind != "balloon" or not L.tail_to or L.surrogate:
            continue
        if tail_style(L, edge_dist(L.box, L.tail_to), L.box[3] - L.box[1]) != "curved":
            continue
        _, poly = tail_geometry(L)
        if any(a <= px <= c and b <= py <= d for px, py in poly for a, b, c, d in shr):
            L.tail_style, L.tail_why = "wedge", "curve-crosses-face"
    return out


def _same_chain(letters: list[Letter], a: Letter, b: Letter) -> bool:
    if a.id == b.id:
        return True
    return any(a in c and b in c for c in chains(letters))


def tail_boxes(letters: list[Letter], pad: float = 8.0) -> list[Box]:
    """Small boxes covering every drawn tail, bubble trail and connector, so a sound effect
    can keep off them (live run, p10: SNAP! sat on a tail)."""
    out: list[Box] = []
    for L in letters:
        if L.kind != "balloon":
            continue
        g = tail_geometry(L)
        if g is not None:
            style, pts = g
            if style == "bubbles":
                out += [(x - r - pad, y - r - pad, x + r + pad, y + r + pad) for x, y, r in pts]
            else:
                ring = list(pts) + [pts[0]]
                for (x0, y0), (x1, y1) in zip(ring, ring[1:]):
                    n = max(1, int(math.dist((x0, y0), (x1, y1)) // 12))
                    for k in range(n + 1):
                        x, y = x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n
                        out.append((x - pad, y - pad, x + pad, y + pad))
        if L.surrogate:
            x, y, r = L.surrogate
            out.append((x - r - pad, y - r - pad, x + r + pad, y + r + pad))
    by_id = {L.id: L for L in letters if L.kind == "balloon"}
    for L in by_id.values():
        if L.links_to in by_id:
            a, b, c, d = connector(L, by_id[L.links_to])
            out.append((min(a, c) - pad, min(b, d), max(a, c) + pad, max(b, d)))
    return out


# --- the model's own inset frame ------------------------------------------------------------


BORDER_LINE_MAX = 0.02  # a drawn border line is at most this share of the side it closes


def inset_frame(im: Image.Image, max_frac: float = .12) -> Box | None:
    """The box inside a frame the model drew itself (a near-white margin closed by a dark
    border line; live run, p8/p9), or None when the art is full-bleed. Deterministic: only a
    white band that ends in a dark *full-width* line counts, so a pale sky never does; and a
    border line is thin, so dark full-bleed art (a night scene, a dark room) never does:
    read as a "line" running to the search limit, it cropped every side by `max_frac` and
    blew the panel's subject up ~1.7x, cut by the frame."""
    a = np.asarray(im.convert("L"), dtype=np.float32)
    H, W = a.shape

    def depth(lines: np.ndarray) -> int:
        n = len(lines)
        limit = int(n * max_frac)
        line_max = max(6, int(n * BORDER_LINE_MAX))
        mean, std = lines.mean(axis=1), lines.std(axis=1)
        k = 0
        while k < limit and mean[k] > 238 and std[k] < 14:
            k += 1
        j = k
        while j < min(k + 8, limit) and mean[j] >= 100:
            j += 1  # the antialiased edge of the border line
        if j >= limit or mean[j] >= 100:
            return 0
        start = j
        while j < limit and mean[j] < 100 and j - start < line_max:
            j += 1  # the border line itself
        if j - start >= line_max and (j >= limit or mean[j] < 100):
            if k == 0:
                return 0  # dark from the edge inwards: the art itself, not a border line
            j = start + line_max  # a white margin, then a line into dark art: cut at the line
        return min(j + 2, limit)

    top, bottom = depth(a), depth(a[::-1])
    left, right = depth(a.T), depth(a.T[::-1])
    if not (top or bottom or left or right):
        return None
    return (float(left), float(top), float(W - right), float(H - bottom))


def fit_window(win, box: Box | None, aspect: float):
    """Keep the registration window inside `box` (the art inside the model's frame): shift it
    in, and shrink it (same aspect) only if it still doesn't fit."""
    if box is None:
        return win
    x0, y0, x1, y1 = win
    if x0 >= box[0] - .5 and y0 >= box[1] - .5 and x1 <= box[2] + .5 and y1 <= box[3] + .5:
        return win
    w = min(x1 - x0, box[2] - box[0], (box[3] - box[1]) * aspect)
    h = w / aspect
    cx = min(max((x0 + x1) / 2, box[0] + w / 2), box[2] - w / 2)
    cy = min(max((y0 + y1) / 2, box[1] + h / 2), box[3] - h / 2)
    return [round(cx - w / 2, 2), round(cy - h / 2, 2), round(cx + w / 2, 2), round(cy + h / 2, 2)]


def _inside_ellipse(b, p, pad: float = 6.0) -> bool:
    cx, cy = center(b)
    rx, ry = (b[2] - b[0]) / 2 + pad, (b[3] - b[1]) / 2 + pad
    return ((p[0] - cx) / rx) ** 2 + ((p[1] - cy) / ry) ** 2 <= 1


def outside(b, target, face_center) -> tuple[float, float]:
    """A tail tip under its own balloon draws no tail (live run, p1: the face's edge sat
    under the balloon). Slide the tip toward the face until it clears the balloon; if the
    whole way is under it, put the tip just past the balloon's edge toward the face."""
    if not _inside_ellipse(b, target):
        return target
    for k in range(1, 21):
        t = k / 20
        q = (target[0] + (face_center[0] - target[0]) * t,
             target[1] + (face_center[1] - target[1]) * t)
        if not _inside_ellipse(b, q):
            return q
    cx, cy = center(b)
    a = math.atan2(face_center[1] - cy, face_center[0] - cx)
    rx, ry = (b[2] - b[0]) / 2, (b[3] - b[1]) / 2
    ea = math.atan2(math.sin(a) / ry, math.cos(a) / rx)
    return (cx + rx * math.cos(ea) + math.cos(a) * 30, cy + ry * math.sin(ea) + math.sin(a) * 30)


def consistent(a: Box, b: Box, rect: Rect, tol: float = .08) -> bool:
    """Two detections of one face agree (E16: one call put a face on the wrong side)."""
    (ax, ay), (bx, by) = center(a), center(b)
    return abs(ax - bx) / rect.w + abs(ay - by) / rect.h <= tol


# --- sound effects --------------------------------------------------------------------------


def clear_sfx(L: Letter, rect: Rect, keep: list[tuple[str, Box]], taken: list[Box]) -> Letter:
    """If the SFX overlaps a screen or face as drawn, move it to the nearest spot inside the
    panel clear of screens, faces and letters (any overlap outweighs any distance)."""

    def cost(c: Letter):
        b = c.box
        pb = (b[0] - SFX_PAD, b[1] - SFX_PAD, b[2] + SFX_PAD, b[3] + SFX_PAD)
        return sum(inter(pb, k) for _, k in keep), sum(inter(pb, t) for t in taken)

    hit0, _ = cost(L)
    if hit0 == 0:
        return L
    why = sorted({kind for kind, k in keep if inter(L.box, k) > 0}) or ["near"]
    x0, y0 = center(L.box)
    best = None
    for fy in np.linspace(.06, .94, 23):
        for fx in np.linspace(.04, .96, 33):
            c = move_sfx(L, rect.w * fx, rect.h * fy)
            b = c.box
            if b[0] < GUTTER or b[2] > rect.w - GUTTER or b[1] < GUTTER or b[3] > rect.h - GUTTER:
                continue
            hk, ht = cost(c)
            sc = (hk + ht) * 50 + math.dist((rect.w * fx, rect.h * fy), (x0, y0))
            if best is None or sc < best[0]:
                best = (sc, c, hk + ht)
    if best is None:
        return L
    _, c, left = best
    c.moved = {"from": [round(x0), round(y0)], "why": why, "overlap_before": round(hit0),
               "overlap_after": round(left)}
    return c


# --- the geometric face test ----------------------------------------------------------------


def shrink(b: Box, k: float = FACE_SHRINK) -> Box:
    sx, sy = (b[2] - b[0]) * k, (b[3] - b[1]) * k
    return (b[0] + sx, b[1] + sy, b[2] - sx, b[3] - sy)


def face_cover(letters: list[Letter], faces: dict[str, Box], rect: Rect
               ) -> dict[str, float | None]:
    """Fraction of each drawn face (box shrunk 15%, clipped to the panel) under our final
    lettering, rasterized exactly as drawn. None when the face is (nearly) out of frame."""
    m = shapes.mask(letters, rect.w, rect.h)
    out: dict[str, float | None] = {}
    for who, b in sorted(faces.items()):
        a, bb, c, d = shrink(b)
        a, bb, c, d = max(a, 0), max(bb, 0), min(c, rect.w), min(d, rect.h)
        if c - a > 4 and d - bb > 4:
            out[who] = round(float(m[round(bb):round(d), round(a):round(c)].mean()), 4)
        else:
            out[who] = None
    return out


def covered_faces(cover: dict[str, float | None]) -> list[str]:
    return sorted(w for w, v in cover.items() if v is not None and v > FACE_COVER_MAX)


# --- post-art balloon re-placement ----------------------------------------------------------


def _covered(box: Box, letters: list[Letter], n: int = 40) -> float:
    """Fraction of a (shrunk) face box under balloons/captions, sampled on an n×n grid."""
    a, b, c, d = box
    xs, ys = np.meshgrid(np.linspace(a, c, n), np.linspace(b, d, n))
    hit = np.zeros_like(xs, dtype=bool)
    for L in letters:
        q = L.box
        if L.kind == "caption":
            hit |= (xs >= q[0]) & (xs <= q[2]) & (ys >= q[1]) & (ys <= q[3])
        elif L.kind == "balloon":
            cx, cy = center(q)
            rx, ry = (q[2] - q[0]) / 2 + 3, (q[3] - q[1]) / 2 + 3
            hit |= ((xs - cx) / rx) ** 2 + ((ys - cy) / ry) ** 2 <= 1
    return float(hit.mean())


def nudge(letters: list[Letter], faces: dict[str, Box], screens: list[Box], rect: Rect
          ) -> tuple[list[Letter], dict] | None:
    """Move one balloon, or one linked chain as a unit, the least distance that leaves every
    drawn face under NUDGE_GOAL, inside the panel, clear of other letters, in reading order.
    Screens are a soft cost. None when no such move exists (re-roll)."""
    shr = []
    for b in faces.values():
        a, bb, c, d = shrink(b)
        shr.append((max(a, 0), max(bb, 0), min(c, rect.w), min(d, rect.h)))
    shr = [f for f in shr if f[2] - f[0] > 4 and f[3] - f[1] > 4]
    speech = [L for L in letters if L.kind == "balloon"]
    groups = [[L.id] for L in speech] + [[L.id for L in c] for c in chains(letters) if len(c) > 1]
    best = None
    for ids in groups:
        if not any(_covered(f, [L for L in speech if L.id in ids]) > 0 for f in shr):
            continue  # this balloon/chain covers no face
        for dx in np.linspace(-NUDGE_MAX * rect.w, NUDGE_MAX * rect.w, 25):
            for dy in np.linspace(-NUDGE_MAX * rect.h, NUDGE_MAX * rect.h, 25):
                cand = [L.model_copy(update={"box": [L.box[0] + dx, L.box[1] + dy,
                                                     L.box[2] + dx, L.box[3] + dy]})
                        if L.id in ids else L for L in letters]
                moved = [L for L in cand if L.id in ids]
                if any(b[0] < GUTTER or b[2] > rect.w - GUTTER or b[1] < GUTTER
                       or b[3] > rect.h - GUTTER for b in (L.box for L in moved)):
                    continue
                others = [L.box for L in cand if L.kind in ("balloon", "caption")
                          and L.id not in ids]
                A = AIR / 2
                if any(inter((m.box[0] - A, m.box[1] - A, m.box[2] + A, m.box[3] + A), o) > 0
                       for m in moved for o in others):
                    continue
                if not order_ok(cand):
                    continue
                cov = max((_covered(f, cand) for f in shr), default=0)
                if cov > NUDGE_GOAL:
                    continue
                scr = sum(inter(m.box, s) for m in moved for s in screens)
                cost = math.hypot(dx, dy) + scr * .01
                if best is None or cost < best[0] - 1e-9:
                    best = (cost, cand, {"ids": ids, "dx": round(float(dx)),
                                         "dy": round(float(dy)), "screen_px": round(float(scr))})
    if best is None:
        return None
    _, cand, how = best
    for L in cand:
        if L.id in how["ids"]:
            L.moved = {"nudge": [how["dx"], how["dy"]]}
    return cand, how


def sides_swapped(sp: PanelSpeech, faces: dict[str, Box]) -> bool:
    """The art put the conversation's left speaker right of its right speaker (E15's p04)."""
    if sp.conversation is None:
        return False
    on = {u.speaker for u in sp.utterances if u.source == "on-panel"}
    left = [w for w in on if sp.side(w) == "left" and w in faces]
    right = [w for w in on if sp.side(w) == "right" and w in faces]
    return any(center(faces[a])[0] > center(faces[b])[0] for a in left for b in right)
