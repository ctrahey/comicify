"""The layout search: camera move × letterer variant until the plan is clear (code, free).

Hard constraints, in order (E14, E16, E17; `research/06-staging.md`, `07-pages-1-2.md`):

1. **Framing**: every listed character's face stays in frame (chin included); if no camera
   move allows it, the speakers' faces (and the holder of a device voice) do. Inserts and
   extreme close-ups are exempt: the shot list decides how much of a figure shows there, and
   so is an over-the-shoulder panel's shoulder figure (its back is to the camera, at an edge).
2. **Zero planned face overlap** and no balloon spilling out of the panel: raise, pull back
   or move the camera sideways, and try narrower wraps, shared rows and, for a single voice,
   the stack at either edge, until nothing covers a projected head.

Moves are tried cheapest first; the first clear plan wins. If none is clear, the plan with
the least overlap is kept and noted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product

from ..models.lettering import CameraMove, Letter, PlannedFace
from ..models.shotlist import Shot
from .layout import PanelSpeech, Rect, _aim_who, order_ok, place, planned_overlap, spill

OBJECT_SHOTS = {Shot.INSERT, Shot.EXTREME_CLOSE_UP}
RISES = (0.0, .04, .08, .12, .16, .2, .25, .3, .4, .5, .6)  # frame heights (.5, .6: Phase 6)
PULLS = (1.0, 1.15, 1.3, 1.6, 2.0)  # 2.0: Phase 6 cartoon heads are larger
SHIFTS = (0.0, -.05, .05, -.1, .1, -.16, .16)  # frame widths
VARIANTS = ((.40, .62), (.31, .62), (.40, .22), (.31, .22))  # (wrap, reply step)
FACE_SCALE = 1.25  # keep-clear radius around a projected head (E14)
ORDER_PENALTY = 1e6  # live run, p10: a shared row put the second line left of the first
SIDE_MARGIN = .08  # a framed face keeps this much of the panel width from the side edges

MOVES = sorted((CameraMove(rise=r, pull=p, shift=s) for r, p, s in product(RISES, PULLS, SHIFTS)),
               key=lambda m: (m.rise / .4 + (m.pull - 1) / .6 + abs(m.shift) / .32,
                              m.rise, m.pull, m.shift))


@dataclass
class Solution:
    move: CameraMove
    letters: list[Letter]
    faces: list[PlannedFace]
    hands: dict[str, list[float]]
    hit: float
    framed: str
    anchor: str | None
    wrap: float
    step: float
    notes: list[str] = field(default_factory=list)


def faces_px(heads: dict, rect: Rect) -> list[PlannedFace]:
    return [PlannedFace(who=w, cx=u * rect.w, cy=v * rect.h, r=r * rect.h * FACE_SCALE)
            for w, (u, v, r) in heads.items()]


def framing(faces: list[PlannedFace], rect: Rect, must: set[str]) -> float:
    """How far the required faces fall outside the frame (0 = fully in, chin too)."""
    o = 0.0
    for f in faces:
        if f.who not in must:
            continue
        mx = max(f.r * 1.5, rect.w * SIDE_MARGIN)  # not pinned to the edge (live run, p1)
        o += max(0, mx - f.cx) + max(0, f.cx - (rect.w - mx))
        o += max(0, f.r * .8 - f.cy) + max(0, f.cy - (rect.h - f.r * 1.3))
    return o


def stand_ins(sp: PanelSpeech, rect: Rect, heads: dict) -> dict:
    """A listed character with no planned head (cropped out of the blocking, E17's p02
    insert) gets a stand-in at their shot-list placement, so their stack sits on their side
    and the tail points where they are drawn."""
    out = dict(heads)
    for c in sp.panel.characters:
        if c.character not in out:
            out[c.character] = (c.placement.x * rect.w, min(c.placement.y, .92) * rect.h)
    return out


def solve(sp: PanelSpeech, rect: Rect, project, obstacles: list[PlannedFace] = (),
          exempt: frozenset[str] = frozenset()) -> Solution:
    """`project(move) -> ({who: (u, v, r)}, {who: (u, v)})` normalized; see `Projector`.
    `obstacles`: fixed keep-clear boxes in panel px (a screen insert's device), unmoved by
    the camera. `exempt`: figures whose faces needn't be framed (an over-the-shoulder
    panel's shoulder)."""
    obstacles = list(obstacles)
    shot = Shot(sp.panel.shot)
    listed = {c.character for c in sp.panel.characters}
    speakers = {_aim_who(sp, u.speaker) for u in sp.utterances}
    voices = {u.speaker for u in sp.utterances}
    anchors = (None, "left", "right") if len(voices) == 1 else (None,)
    if shot in OBJECT_SHOTS:
        passes = [(set(), "exempt")]
    else:
        # Phase 6: between "everyone" and "the speakers", the panel's main character (p8: a
        # big foreground head no move could frame with the rest fell out of the panel).
        main = {sp.panel.characters[0].character} if sp.panel.characters else set()
        passes = [((listed | speakers) - exempt, "all")]
        if (main | speakers) - exempt not in (passes[0][0], speakers - exempt):
            passes.append(((main | speakers) - exempt, "main"))
        passes.append((speakers - exempt, "speakers"))
    best: Solution | None = None
    for must, label in passes:
        for mv in MOVES:
            heads, hands = project(mv)
            faces = faces_px(heads, rect)
            if framing(faces, rect, must) > 0:
                continue
            faces += obstacles
            hp = {f.who: (f.cx, f.cy + f.r * .2) for f in faces}
            hp = stand_ins(sp, rect, hp)
            hx = {w: [u * rect.w, v * rect.h] for w, (u, v) in hands.items()}
            done = False
            for anchor in anchors:
                for wrap, step in VARIANTS:
                    letters = place(sp, rect, faces, hp, hx, wrap, step, anchor)
                    hit = planned_overlap(letters, faces) + spill(letters, rect) * 4
                    if not order_ok(letters):  # a shared row must still read left → right
                        hit += ORDER_PENALTY
                    if best is None or hit < best.hit - 1e-9:
                        best = Solution(mv, letters, faces, hx, hit, label, anchor, wrap, step)
                    if hit == 0:
                        done = True
                        break
                if done:
                    break
            if done or not faces:
                break
        if best is not None and best.hit == 0:
            break
    if best is None:  # no move frames the faces: keep the base camera and say so
        mv = MOVES[0]
        heads, hands = project(mv)
        faces = faces_px(heads, rect) + obstacles
        hp = stand_ins(sp, rect, {f.who: (f.cx, f.cy + f.r * .2) for f in faces})
        hx = {w: [u * rect.w, v * rect.h] for w, (u, v) in hands.items()}
        letters = place(sp, rect, faces, hp, hx)
        best = Solution(mv, letters, faces, hx, planned_overlap(letters, faces)
                        + spill(letters, rect) * 4, "none", None, .4, .62,
                        ["no camera move keeps the speakers' faces in frame"])
    if best.framed == "main":
        best.notes.append("not every listed face fits in frame with the lettering; the main "
                          "character's and the speakers' do")
    if best.framed == "speakers":
        best.notes.append("not every listed face fits in frame with the lettering; the "
                          "speakers' faces do")
    if best.hit > 0:
        best.notes.append(f"no camera move clears every face (planned overlap "
                          f"{best.hit:.0f} px²); kept the least")
    for c in sp.panel.characters:
        if c.character not in {f.who for f in best.faces}:
            best.faces.append(PlannedFace(who=c.character, cx=c.placement.x * rect.w,
                                          cy=min(c.placement.y, .92) * rect.h, r=0,
                                          stand_in=True))
    return best
