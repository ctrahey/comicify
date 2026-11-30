"""Per-panel blocking: the shot list + composition → a 3D scene, a camera, and figure boxes.

`plan_panel` is pure data in, data out (a `Blocking`, written as `figures.yaml`);
`scene_for` rebuilds the 3D scene from that data alone, so the clay and depth
renders depend only on `figures.yaml` and an unrelated edit (an expression, a
line of dialogue) leaves them byte-identical.

What the scene is built from (all existing intermediates):

    shot size + angle   → camera distance, height, field of view
    composition figures → lateral position (x), depth plane, facing
    shot-list pose      → a named pose from `poses.yaml` (unknown → by stance, noted)
    character visual    → height, body plan (biped, quadruped, group), build (`bodies.py`:
                          head size, girth, ears, a tortoise's shell)
    set furniture       → what a seated figure sits on or leans against, a desk, a car
                          (`furniture.py`; the set's `furniture`, else its landmarks)
    panel light         → key-light direction
    lettering plan      → the camera rises / pulls back until heads clear the letters

Camera rules (Phase 6): inserts, and extreme close-ups about a hand or a prop, frame the
hands, not the head; an over-the-shoulder shot puts the shoulder figure's back to the
camera at a frame edge and aims past it at the subject (or, alone, at their hands); a
low angle looks up at the subject from above the floor, a high angle looks down at it.

Ported from `creativity-spike/blocking3d.py` (E5–E7) and the E14/E16 camera search.
"""

from __future__ import annotations

import math
import re
from typing import Literal

import numpy as np
from pydantic import Field

from ..models.base import Model
from ..models.cast import Character
from ..models.composition import PanelComposition
from ..models.scenery import Set
from ..models.shotlist import Panel, Shot, TextKind
from . import furniture as fur
from .bodies import HUMAN_HEAD, Build, build_for, quadruped_pose
from .poses import PoseLibrary, library, resolve
from .scene import BoxP, Camera, Capsule, Dome, Scene

VERSION = 5  # bump when the geometry changes: every clay re-renders

HUMAN_M = 1.75  # a relative_height of 1.0, in metres
CLAY_MAX_SIDE = 896  # px; the clay is a staging reference, not a final

# camera distance from the subject (m, for a 1.75 m subject) and vertical FOV (deg)
SHOT_CAM = {Shot.ESTABLISHING: (6.5, 45), Shot.WIDE: (4.6, 45), Shot.MEDIUM: (2.3, 40),
            Shot.OVER_THE_SHOULDER: (2.0, 40), Shot.CLOSE_UP: (0.95, 36),
            Shot.EXTREME_CLOSE_UP: (0.55, 34), Shot.INSERT: (0.7, 36)}
ANGLE_UP = {"eye-level": 0.0, "high": 1.3, "low": -0.7, "dutch": 0.0}  # m, for 1.75 m
PLANE_Z = {"foreground": 0.45, "midground": 0.0, "background": -0.9}  # × camera distance
YAW = {"right": 0.0, "left": math.pi, "viewer": math.pi / 2, "away": -math.pi / 2}
TONES = (0.62, 0.48, 0.70, 0.55, 0.66, 0.52)
PROP_TONE = 0.40
CLOSE = {Shot.CLOSE_UP, Shot.EXTREME_CLOSE_UP}
HANDS = {Shot.INSERT}  # inserts frame what the hands do, not heads
# An extreme close-up frames the hands too when it is about a hand or a prop (Phase 6);
# about an eye, a grin or a face, it frames the face.
HAND_WORDS = ("hand", "paw", "wrist", "finger", "thumb", "watch", "phone", "device", "screen",
              "button", "tap", "hold", "grip", "key", "prop", "hoof", "claw")
FACE_WORDS = ("eye", "face", "grin", "smile", "mouth", "nose", "brow", "tear", "wink", "stare",
              "glare", "expression", "lips", "whisker", "pupil", "lid")
# Angle checks (degrees of pitch; + looks down): a high angle looks down at least this much,
# a low angle up at least this much, from at least FLOOR_CLEAR above the floor.
HIGH_PITCH = 20.0
LOW_PITCH = 8.0
FLOOR_CLEAR = 0.06  # m, for a 1.75 m subject
OTS_NEAR = 0.55  # the shoulder figure stands this share of the way to the camera
OTS_EDGE = 0.55  # and this share of the half-frame toward its edge
# alone, over their own shoulder: the camera's sideways offset (× height), then a pan until
# the head projects within this share of a side edge
OTS_ALONE_SIDE = .3
OTS_ALONE_EDGE = .22
LOW_AIM = {Shot.MEDIUM, Shot.OVER_THE_SHOULDER}  # shots aimed at a reclining/lying face
LOW_POSES = ("reclining", "reclining-wrist", "lying")
INTERIOR = ("office", "room", "kitchen", "interior", "indoor", "hallway", "lobby", "cab ")
QUADRUPEDS = ("tortoise", "turtle", "dog", "puppy", "cat", "kitten", "horse", "pony", "cow",
              "pig", "sheep", "goat", "lion", "tiger", "wolf", "deer", "elephant", "bear")
UPRIGHT = ("upright", "bipedal", "two legs", "hind legs", "walks like a person")
# "upright" about a part, not the body ("an upright wagging tail", "upright ears")
UPRIGHT_PART = re.compile(r"\bupright\s+(?:[a-z-]+\s+)?(?:tail|ears?|mane|fins?|whiskers|"
                          r"horns?|antennae?|collar|crest|tufts?)\b")
NUMBERS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}

# Mannequin bones: (joint, joint or None for a sphere, radius × height)
BONES = [("head", None, .075), ("neck", "pelvis", .085), ("l_sho", "r_sho", .045),
         ("l_sho", "l_elb", .036), ("l_elb", "l_wri", .03), ("r_sho", "r_elb", .036),
         ("r_elb", "r_wri", .03), ("l_hip", "r_hip", .06), ("l_hip", "l_knee", .055),
         ("l_knee", "l_ank", .042), ("r_hip", "r_knee", .055), ("r_knee", "r_ank", .042),
         ("l_wri", None, .035), ("r_wri", None, .035)]


# --- the figures.yaml model ------------------------------------------------------------


class Pt(Model):
    x: float
    y: float


class ScreenBox(Model):
    x_min: float
    y_min: float
    x_max: float
    y_max: float


class BlockedFigure(Model):
    character: str
    body: Literal["biped", "quadruped", "group"]
    pose: str = Field(description="Library pose used for the mannequin.")
    pose_slug: str = Field(description="The shot list's pose, as written.")
    height_m: float
    length_m: float | None = None  # quadrupeds: nose-to-tail
    origin: list[float]
    yaw: float
    tone: float
    count: int = 1
    head: Pt | None = None  # projected face center, panel-normalized
    head_r: float = 0.0  # face radius in panel heights
    hand: Pt | None = None
    box: ScreenBox | None = None  # projected silhouette, clipped to the frame
    in_frame: bool = True
    mirror: bool | None = None  # left/right swapped so a raised arm is away from the camera
    build: Build | None = None  # proportions (`bodies.py`); None: the default mannequin
    shoulder: bool | None = None  # over-the-shoulder: back to the camera, at a frame edge


class CameraSpec(Model):
    pos: list[float]
    target: list[float]
    vfov: float
    rise: float = 0.0  # how far the lettering search raised it (frame heights)
    pull: float = 1.0  # and pulled it back
    shift: float = 0.0  # and moved it sideways (frame widths, + = right)


class PlaceholderBox(Model):
    role: str  # "seat" | "backrest" | "surface" | "vehicle"
    center: list[float]
    half: list[float]
    shape: str | None = None  # None: a box; "trunk" (upright cylinder) | "dome" (a mound)
    yaw: float | None = None  # turned with its user (None: axis-aligned)
    name: str | None = None  # the set furniture it stands for (the prompt names it)


class DevicePlate(Model):
    """A composite screen insert's device (Phase 4), panel-normalized boxes [x0, y0, x1, y1]:
    drawn flat over the clay with a key-magenta glass; code fills the drawn glass later."""

    prop: str
    screen: str
    kind: str  # watch | phone | screen
    body: list[float]
    body_r: float  # corner radius, panel heights
    glass: list[float]
    glass_r: float
    strap: list[float] | None = None
    arm: list[float] | None = None  # a watch's wearer's forearm, reaching in from below


class Blocking(Model):
    panel: str
    version: int = VERSION
    width: int
    height: int
    shot: str
    camera: CameraSpec
    light: list[float]
    wall_z: float | None = None
    figures: list[BlockedFigure] = Field(default_factory=list)
    boxes: list[PlaceholderBox] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    device: DevicePlate | None = None  # composite screen inserts only (Phase 4)

    @property
    def aspect(self) -> float:
        return self.width / self.height

    def figure(self, character: str) -> BlockedFigure | None:
        return next((f for f in self.figures if f.character == character), None)


# --- helpers --------------------------------------------------------------------------


def _r(v: float, n: int = 4) -> float:
    return float(round(float(v), n)) + 0.0  # +0.0: no "-0.0" in the YAML


def _vec(a) -> list[float]:
    return [_r(x) for x in a]


def frame_size(aspect: float, max_side: int = CLAY_MAX_SIDE) -> tuple[int, int]:
    if aspect >= 1:
        return max_side, max(16, round(max_side / aspect))
    return max(16, round(max_side * aspect)), max_side


def body_plan(character: Character, is_group: bool) -> str:
    if is_group:
        return "group"
    v = character.visual
    words = UPRIGHT_PART.sub(" ", f"{v.species} {v.silhouette} {v.proportions}".lower())
    if any(u in words for u in UPRIGHT):
        return "biped"
    if v.width_ratio > 1.0 or any(q in v.species.lower() for q in QUADRUPEDS):
        return "quadruped"
    return "biped"


def group_size(character: Character) -> int:
    text = f"{character.visual.species} {character.visual.silhouette}".lower()
    m = re.search(r"(?:group|crowd|row|cluster|band) of (\d+|" + "|".join(NUMBERS) + r")", text)
    if not m:
        return 4
    n = m.group(1)
    return max(2, min(6, int(n) if n.isdigit() else NUMBERS[n]))


def light_dir(panel: Panel) -> tuple[float, float, float]:
    text = (panel.light or "").lower()
    x = .7 if "right" in text else (-.7 if "left" in text else -.3)
    y = .3 if any(k in text for k in ("below", "under")) else .8
    return (x, y, .6)


def _place(joints, height, origin, yaw) -> dict[str, np.ndarray]:
    """Body space → world. Yaw 0 faces screen-right, +pi/2 faces the camera."""
    f = np.array([math.cos(yaw), 0, math.sin(yaw)])
    left = np.array([f[2], 0, -f[0]])
    up = np.array([0.0, 1.0, 0.0])
    return {k: origin + height * (x * f + y * up + z * left) for k, (x, y, z) in joints.items()}


def reshape(joints, b: Build):
    """A pose's joints for a build: the head resized, the body below it shrunk to fit and
    widened or narrowed (the default build leaves the joints exactly as they are)."""
    k = (1 - b.head) / (1 - HUMAN_HEAD)
    out = {n: (x * k, y * k, z * k * b.width) for n, (x, y, z) in joints.items() if n != "head"}
    hx, hy, hz = joints["head"]
    nx, ny, nz = joints["neck"]
    g = b.head / HUMAN_HEAD
    n = out["neck"]
    out["head"] = (n[0] + (hx - nx) * g, n[1] + (hy - ny) * g, n[2] + (hz - nz) * g)
    return out


def _ears(scene: Scene, head, head_r, up_dir, f, height, ears, tone) -> None:
    """Two ears from the crown along the head's own up (so a lying figure's ears lie flat)."""
    side = np.cross(up_dir, f)
    n = np.linalg.norm(side)
    side = side / n if n > 1e-6 else np.array([0.0, 0.0, 1.0])
    r = max(.012, .22 * head_r)
    for k in (-1, 1):
        base = head + up_dir * head_r * .7 + side * k * head_r * .38
        d = up_dir * .95 - f * .18 + side * k * .14
        d = d / np.linalg.norm(d)
        tip = base + d * (ears * height - r)
        scene.capsules.append(Capsule(base, tip, r, tone))


def _mannequin(scene: Scene, joints, height, origin, yaw, tone, build: Build | None = None
               ) -> dict[str, np.ndarray]:
    if build is not None:
        joints = reshape(joints, build)
    P = _place(joints, height, origin, yaw)
    for a, b, r in BONES:
        A = P[a]
        B = P[b] if b else P[a] + 1e-4
        if build is not None:
            r = build.head / 2 if a == "head" else r * build.girth
        scene.capsules.append(Capsule(A, B, r * height, tone))
    f = np.array([math.cos(yaw), 0, math.sin(yaw)])  # a nose shows the facing
    g = build.head / HUMAN_HEAD if build is not None else 1.0
    nose = P["head"] + f * 0.07 * height * g
    scene.capsules.append(Capsule(nose, nose + 1e-4, 0.022 * height * g, tone))
    if build is not None and build.ears:
        u = P["head"] - P["neck"]
        _ears(scene, P["head"], build.head / 2 * height, u / np.linalg.norm(u), f, height,
              build.ears, tone)
    return P


def _quadruped(scene: Scene, height, length, origin, yaw, tone, pose: str = "quadruped",
               build: Build | None = None) -> dict:
    """A four-legged figure in one of `bodies.QUADRUPED_POSES`; a shell build is a dome on
    stubby legs. Returns its head, head radius and front paw."""
    if build is not None and build.shell:
        return _shelled(scene, height, length, origin, yaw, tone, pose, build)
    f = np.array([math.cos(yaw), 0, math.sin(yaw)])
    s = np.array([-f[2], 0, f[0]])
    up = np.array([0.0, 1.0, 0.0])
    lying = pose == "quadruped-lying"
    leg = height * (0.08 if lying else 0.24)
    body_r = height * .36
    cy = leg + body_r
    a, b = origin + up * cy - f * length * .28, origin + up * cy + f * length * .28
    head = b + f * (length * .16 + body_r * .5) + up * height * .12
    if pose == "quadruped-sitting":  # haunches on the ground, chest up, head high
        a = origin + up * body_r * .95 - f * length * .16
        b = origin + up * (cy + height * .1) + f * length * .2
        head = b + f * (length * .1 + body_r * .3) + up * height * .3
    elif pose == "quadruped-running":  # stretched low, head forward
        a, b = a - up * cy * .08, b - up * cy * .08
        head = b + f * (length * .22 + body_r * .5) + up * height * .04
    scene.capsules.append(Capsule(a, b, body_r, tone))
    scene.capsules.append(Capsule(head, head + 1e-4, height * .2, tone))
    paw = b + f * body_r - up * cy * .8
    far = -1 if s[2] > 0 else 1  # the side away from the camera
    stride = {"quadruped-walking": (.14, -.1, -.1, .14),
              "quadruped-running": (.3, .22, -.3, -.24)}.get(pose)
    for e, front in ((a, False), (b, True)):
        for side in (-1, 1):
            top = e + s * side * body_r * .6
            if stride is None and pose in ("quadruped", "quadruped-lying"):
                foot = top - up * cy * .98  # Phase 1's legs, unchanged
            elif pose == "quadruped-sitting" and not front:  # folded under, feet forward
                foot = top + f * height * .3 - up * (top[1] - height * .05)
            elif pose == "quadruped-waving" and front and side == far:
                foot = top + f * height * .3 + up * height * .28
                paw = foot
            else:
                off = stride[(0 if front else 2) + (side > 0)] if stride else 0.0
                lift = .06 if pose == "quadruped-running" else .0
                foot = top + f * height * off - up * (top[1] - height * (.02 + lift))
            scene.capsules.append(Capsule(top, foot, height * .12, tone))
    if build is not None and build.ears:
        _ears(scene, head, height * .2, up, f, height, build.ears, tone)
    return {"head": head, "head_r": height * .2, "l_wri": paw}


def _shelled(scene: Scene, h, length, origin, yaw, tone, pose: str, build: Build) -> dict:
    """A tortoise: a dome shell cut flat underneath, stubby legs below its rim, a small head
    on a short neck. Lying or sitting, it settles on the ground with its legs tucked in."""
    f = np.array([math.cos(yaw), 0, math.sin(yaw)])
    s = np.array([-f[2], 0, f[0]])
    up = np.array([0.0, 1.0, 0.0])
    rx, rz = .5 * length * .85, .5 * length * .64
    low = pose in ("quadruped-lying", "quadruped-sitting")
    base = .03 * h if low else .15 * h
    scene.domes.append(Dome(origin + up * base, np.array([rx, .95 * h - .15 * h, rz]), yaw,
                            float(origin[1] + base), tone))
    hr = build.head / 2 * h
    neck_at = {"quadruped-lying": (.7, .1), "quadruped-running": (.8, .22),
               "quadruped-sitting": (.75, .2)}.get(pose, (.75, .15))
    head_at = {"quadruped-lying": (.06, hr - base), "quadruped-running": (.22, .25),
               "quadruped-sitting": (.08, .38)}.get(pose, (.1, .3))
    neck = origin + f * rx * neck_at[0] + up * (base + neck_at[1] * h)
    head = origin + f * (rx + head_at[0] * h) + up * (base + head_at[1] * h)
    scene.capsules.append(Capsule(neck, head, .4 * hr, tone))
    scene.capsules.append(Capsule(head, head + 1e-4, hr, tone))
    paw = origin + f * rx * .55 + up * .05 * h
    if not low:
        far = -1 if s[2] > 0 else 1
        stride = {"quadruped-walking": (.08, -.06, -.06, .08),
                  "quadruped-running": (.16, .12, -.16, -.12)}.get(pose, (0, 0, 0, 0))
        for front in (False, True):
            for side in (-1, 1):
                top = origin + f * rx * (.55 if front else -.55) + s * side * rz * .62 \
                    + up * (base + .06 * h)
                if pose == "quadruped-waving" and front and side == far:
                    foot = top + f * .32 * h + s * side * .12 * h + up * .26 * h
                    paw = foot
                else:
                    off = stride[(0 if front else 2) + (side > 0)]
                    foot = top + f * off * h - up * (top[1] - origin[1] - .05 * h)
                scene.capsules.append(Capsule(top, foot, .09 * h, tone))
    return {"head": head, "head_r": hr, "l_wri": paw}


def seat_boxes(figs: list[BlockedFigure], lib: PoseLibrary, set_: Set | None = None
               ) -> list[PlaceholderBox]:
    """Something to sit on, lean against or work at for each biped whose pose needs it:
    the set's furniture when it has some that fits (`furniture.py`), else a generic box."""
    out = []
    for f in figs:
        if f.body != "biped":
            continue
        stance = lib[f.pose].stance
        k = (1 - f.build.head) / (1 - HUMAN_HEAD) if f.build else 1.0
        slug = f.pose_slug.lower()
        if stance == "sitting":
            if f.pose in ("reclining", "reclining-wrist"):
                out.append(_backrest(f, fur.pick(set_, "backrest"), k))
            else:
                out.append(_seat(f, fur.pick(set_, "seat"), k))
                car = fur.pick(set_, "vehicle") if any(w in slug for w in fur.VEHICLE_WORDS) \
                    or _set_is_vehicle(set_) else None
                if car is not None:
                    out.append(_in_front(f, car, "vehicle", k, top=.5))
        if f.pose in fur.SURFACE_POSES or any(w in slug for w in fur.SURFACE_WORDS):
            desk = fur.pick(set_, "surface")
            if desk is not None:
                out.append(_in_front(f, desk, "surface", k))
    return out


def _set_is_vehicle(set_: Set | None) -> bool:
    if set_ is None:
        return False
    text = f"{set_.id} {set_.name}".lower()
    return any(re.search(r"\b" + w + r"s?\b", text)
               for w in ("car", "cab", "taxi", "truck", "van", "bus", "vehicle"))


def _frame(f: BlockedFigure):
    o = np.array(f.origin)
    fw = np.array([math.cos(f.yaw), 0, math.sin(f.yaw)])
    return o, fw, -fw


def _seat(f: BlockedFigure, it, k: float) -> PlaceholderBox:
    o, _, back = _frame(f)
    if it is None:  # Phase 1's generic seat
        c = o + back * .03 * f.height_m + np.array([0, .14 * f.height_m, 0])
        return PlaceholderBox(role="seat", center=_vec(c), half=_vec([.13 * f.height_m] * 3))
    kind = fur.KINDS[it.kind]
    sc = f.height_m / HUMAN_M
    w, _, d = fur.size_of(it)
    top = .27 * f.height_m * k  # the sitter's thighs
    half = [d / 2 * sc, top / 2, w / 2 * sc]
    c = o + back * (d / 2 * sc - .1 * f.height_m * k) + np.array([0, top / 2, 0])
    shape = None if kind.shape == "box" else kind.shape
    if shape == "trunk":
        half = [w / 2 * sc, top / 2, w / 2 * sc]
    return PlaceholderBox(role="seat", center=_vec(c), half=_vec(half), shape=shape,
                          yaw=_r(f.yaw) if shape is None else None, name=it.name)


def _backrest(f: BlockedFigure, it, k: float) -> PlaceholderBox:
    o, _, back = _frame(f)
    if it is None:  # Phase 1's generic backrest
        c = o + back * .32 * f.height_m + np.array([0, .3 * f.height_m, 0])
        return PlaceholderBox(role="backrest", center=_vec(c),
                              half=_vec([.12 * f.height_m, .3 * f.height_m, .2 * f.height_m]))
    kind = fur.KINDS[it.kind]
    sc = f.height_m / HUMAN_M
    w, h, d = fur.size_of(it)
    contact = .2 * f.height_m * k  # the shoulders' distance behind the hips
    if kind.shape == "trunk":
        r = w / 2 * sc
        c = o + back * (contact + r) + np.array([0, h * sc / 2, 0])
        return PlaceholderBox(role="backrest", center=_vec(c), half=_vec([r, h * sc / 2, r]),
                              shape="trunk", name=it.name)
    if kind.shape == "dome":
        c = o + back * (contact + d / 2 * sc)
        return PlaceholderBox(role="backrest", center=_vec(c),
                              half=_vec([d / 2 * sc, max(h * sc, .5 * f.height_m * k),
                                         w / 2 * sc]),
                              shape="dome", yaw=_r(f.yaw), name=it.name)
    hh = max(h * sc, .5 * f.height_m * k) / 2
    c = o + back * (contact + d / 2 * sc) + np.array([0, hh, 0])
    return PlaceholderBox(role="backrest", center=_vec(c), half=_vec([d / 2 * sc, hh, w / 2 * sc]),
                          yaw=_r(f.yaw), name=it.name)


def _in_front(f: BlockedFigure, it, role: str, k: float, top: float | None = None
              ) -> PlaceholderBox:
    """A desk, counter or a vehicle's dashboard in front of its user, its top just under the
    hands (seated: .42 of the height; standing: .5)."""
    o, fw, _ = _frame(f)
    sc = f.height_m / HUMAN_M
    w, h, d = fur.size_of(it)
    if top is None:
        top = .42 if lib_seated(f) else .5
    hh = top * f.height_m * k / 2
    c = o + fw * (.24 * f.height_m * k + d / 2 * sc) + np.array([0, hh, 0])
    return PlaceholderBox(role=role, center=_vec(c), half=_vec([d / 2 * sc, hh, w / 2 * sc]),
                          yaw=_r(f.yaw), name=it.name)


def lib_seated(f: BlockedFigure) -> bool:
    return library()[f.pose].stance == "sitting"


# --- building -------------------------------------------------------------------------


class _Builder:
    def __init__(self, panel: Panel, comp: PanelComposition, characters: dict[str, Character],
                 groups: set[str], set_: Set | None, lib: PoseLibrary):
        self.panel, self.comp, self.characters = panel, comp, characters
        self.groups, self.set, self.lib = groups, set_, lib
        self.notes: list[str] = []

    def figures(self, dist: float, hfov_t: float) -> list[BlockedFigure]:
        by_char = {c.character: c for c in self.panel.characters}
        out = []
        placements = self.comp.figures or []
        if not placements and self.panel.characters:  # an older composition: use the shot list
            from ..models.composition import FigurePlacement
            placements = [FigurePlacement(character=c.character, x=c.placement.x,
                                          ground=c.placement.y, stance=c.stance, plane=c.plane,
                                          facing=c.facing) for c in self.panel.characters]
        for i, f in enumerate(placements):
            ch = self.characters.get(f.character)
            if ch is None:
                self.notes.append(f"{f.character}: no character file; not blocked")
                continue
            cp = by_char.get(f.character)
            slug = cp.pose if cp else "standing"
            body = body_plan(ch, f.character in self.groups)
            h = HUMAN_M * ch.visual.relative_height
            z = PLANE_Z.get(str(f.plane), 0.0) * dist
            depth = dist - z
            x = (f.x - .5) * 2 * hfov_t * depth
            facing = str(f.facing)
            yaw = YAW.get(facing, YAW["viewer"])
            if facing in ("right", "left"):  # three-quarter toward the camera reads better
                yaw += 0.45 if facing == "right" else -0.45
            m = resolve(slug, str(f.stance), self.lib)
            pose = m.name
            if note := m.note(f.character, slug):
                self.notes.append(note)
            if body == "quadruped":
                pose = quadruped_pose(pose, str(f.stance))
            # a one-armed pose keeps its raised arm on the far side, off the face (p3's clay)
            mirror = (body == "biped" and self.lib[pose].raised == "l"
                      and -math.cos(yaw) > 0) or None
            build = build_for(ch, body)
            length = _r(max(1.4, ch.visual.width_ratio) * h) if body == "quadruped" else None
            out.append(BlockedFigure(
                character=f.character, body=body, pose=pose, pose_slug=slug, height_m=_r(h),
                length_m=length,
                origin=_vec([x, 0.0, z]), yaw=_r(yaw), tone=TONES[i % len(TONES)],
                count=group_size(ch) if body == "group" else 1, mirror=mirror, build=build))
        return out

    def over_shoulder(self, figs: list[BlockedFigure], dist: float, hfov_t: float) -> None:
        """Restage an over-the-shoulder panel: the shoulder figure near the camera at a frame
        edge, its back to us, turned to the subject, who turns toward it."""
        who = shoulder_of(self.panel, self.groups)
        sh = next((f for f in figs if f.character == who), None)
        if sh is None:
            return
        sh.shoulder = True
        subject = next((f for f in figs if f.character != who and f.body != "group"), None)
        if subject is None:  # alone: looking over their shoulder at what their hands hold
            sh.yaw = _r(YAW["away"] + (0.35 if sh.origin[0] <= 0 else -0.35))
            sh.mirror = None
            self.notes.append(f"over the shoulder: {who} seen from behind, aimed at the hands")
            return
        sx, _, sz = subject.origin
        side = -1.0 if sx >= 0 else 1.0  # the shoulder takes the side the subject isn't on
        z = sz + (dist - sz) * OTS_NEAR
        x = _ots_aim_x(sx, sz, side, dist, hfov_t) + side * OTS_EDGE * hfov_t * (dist - z)
        sh.origin = _vec([x, 0.0, z])
        sh.yaw = _r(math.atan2(sz - z, sx - x))
        subject.yaw = _r(math.atan2(z - sz, x - sx) * .5 + YAW["viewer"] * .5)
        for f in (sh, subject):
            f.mirror = (f.body == "biped" and self.lib[f.pose].raised == "l"
                        and -math.cos(f.yaw) > 0) or None
        self.notes.append(f"over the shoulder: {who} in the foreground, back to the camera, "
                          f"facing {subject.character}")

    def about_hands(self) -> bool:
        """An extreme close-up about a hand or a prop (not an eye or a face)."""
        p = self.panel
        text = " ".join([p.description, *(c.action or "" for c in p.characters),
                         *(c.pose for c in p.characters)]).lower()
        hand = sum(len(re.findall(r"\b" + w, text)) for w in HAND_WORDS)
        face = sum(len(re.findall(r"\b" + w, text)) for w in FACE_WORDS)
        hand += sum(2 for pp in p.props if pp.screen or pp.held_by)
        return hand >= face if (hand or face) else bool(p.props)

    def check_angle(self, cam: Camera, s: float) -> Camera:
        """A high angle looks down at least HIGH_PITCH degrees, a low angle up at least
        LOW_PITCH from above the floor; eye level is left alone."""
        angle = str(self.panel.angle)
        if angle not in ("high", "low"):
            return cam
        pos, tgt = cam.pos.copy(), cam.target.copy()
        run = float(np.hypot(pos[0] - tgt[0], pos[2] - tgt[2]))
        pitch = math.degrees(math.atan2(pos[1] - tgt[1], run))  # + looks down
        floor = FLOOR_CLEAR * max(s, .4)
        if angle == "high" and pitch < HIGH_PITCH:
            pos[1] = tgt[1] + run * math.tan(math.radians(HIGH_PITCH))
            self.notes.append(f"high angle: camera raised to look down {HIGH_PITCH:.0f}° "
                              f"(was {pitch:.0f}°)")
        elif angle == "low" and (pitch > -LOW_PITCH or pos[1] < floor):
            pos[1] = max(floor, min(pos[1], tgt[1] - run * math.tan(math.radians(LOW_PITCH))))
            if pos[1] - tgt[1] > -run * math.tan(math.radians(LOW_PITCH)) + 1e-9:
                tgt[1] = pos[1] + run * math.tan(math.radians(LOW_PITCH))
            self.notes.append(f"low angle: camera {pos[1]:.2f} m above the floor, looking up "
                              f"{LOW_PITCH:.0f}° or more (was {-pitch:.0f}°)")
        return Camera(pos, tgt, cam.vfov, cam.roll)

    def build(self, search=None) -> Blocking:
        p, comp = self.panel, self.comp
        shot = Shot(p.shot)
        aspect = comp.aspect or 1.5
        w, h = frame_size(aspect)
        base_dist, vfov = SHOT_CAM.get(shot, SHOT_CAM[Shot.MEDIUM])
        hfov_t = math.tan(math.radians(vfov) / 2) * aspect

        # The camera scales with the subject: a close-up of a tortoise is closer than of a hare.
        heights = [HUMAN_M * c.visual.relative_height for cid, c in self.characters.items()
                   if any(f.character == cid for f in comp.figures)] or [HUMAN_M]
        if shot in CLOSE and p.characters and p.characters[0].character in self.characters:
            subject = HUMAN_M * self.characters[p.characters[0].character].visual.relative_height
        else:
            subject = max(heights)
        s = min(1.2, max(0.25, subject / HUMAN_M))
        dist = base_dist * s
        figs = self.figures(dist, hfov_t)
        if shot == Shot.OVER_THE_SHOULDER:
            self.over_shoulder(figs, dist, hfov_t)

        blocking = Blocking(panel=p.id, width=w, height=h, shot=str(shot),
                            camera=CameraSpec(pos=[0, 0, dist], target=[0, 0, 0], vfov=vfov),
                            light=_vec(light_dir(p)), figures=figs)
        text = f"{p.set} {self.set.name if self.set else ''} " \
               f"{self.set.description if self.set else ''}".lower()
        if any(k in text for k in INTERIOR):
            blocking.wall_z = _r(-2.6 * max(s, .6))
        blocking.boxes += seat_boxes(figs, self.lib, self.set)

        # Aim: the group's chest; the main face for close-ups; the hands for inserts and
        # hand/prop extreme close-ups; past the shoulder at the subject's face.
        scene, parts = scene_for(blocking, self.lib, with_parts=True)
        heads = [parts[f.character]["head"] for f in figs]
        top = max([hd[1] for hd in heads], default=.85 * HUMAN_M * s)
        eye = max(0.9 * top, 0.45 * subject, 0.3)
        up = ANGLE_UP.get(str(p.angle), 0.0) * s
        if figs:
            xs = [hd[0] for hd in heads]
            tx, ty = (min(xs) + max(xs)) / 2, eye - .25 * s
        else:
            tx, ty = 0.0, eye - .25 * s
        main = figs[0].character if figs else None
        if p.characters and p.characters[0].character in parts:
            main = p.characters[0].character
        hands = shot in HANDS or (shot == Shot.EXTREME_CLOSE_UP and self.about_hands())
        cam, tz = None, 0.0
        shoulder = next((f for f in figs if f.shoulder), None)
        if hands:  # whose hands: the prop's holder, else the main character
            holder = next((pp.held_by for pp in p.props if pp.held_by in parts), None)
            main = holder or main
        if main and hands:
            wr = parts[main]["l_wri"]
            tx, ty, tz = wr[0], wr[1], wr[2]  # aimed at the hand itself (Phase 6)
            up = max(up, .5 * s)
            if shot == Shot.EXTREME_CLOSE_UP:
                eye = ty
        elif shoulder is not None:
            subject = next((f for f in figs if not f.shoulder and f.body != "group"), None)
            sh = parts[shoulder.character]
            if subject is None:  # over their own shoulder, at their hands
                wr = sh["l_wri"]
                back = np.array([-math.cos(shoulder.yaw), 0, -math.sin(shoulder.yaw)])
                side = np.array([-math.sin(shoulder.yaw), 0, math.cos(shoulder.yaw)])
                pos = sh["head"] + back * .45 * shoulder.height_m + \
                    side * OTS_ALONE_SIDE * shoulder.height_m + \
                    np.array([0, .1 * shoulder.height_m, 0])
                cam = Camera(pos, np.array(wr, float), vfov)
                # Pan until the head sits at a frame edge, the hands still in frame: aimed
                # squarely at the hands, a broad figure's back fills the frame.
                hu = cam.project(sh["head"], aspect)[0]
                right = cam.basis()[1] * (1.0 if hu < .5 else -1.0)
                for d in np.linspace(0, .5 * shoulder.height_m, 26)[1:]:
                    if min(hu, 1 - hu) <= OTS_ALONE_EDGE:
                        break
                    moved = Camera(pos, np.array(wr, float) + right * d, vfov)
                    u = moved.project(sh["head"], aspect)[0]
                    w = moved.project(wr, aspect)[0]
                    if not .2 <= w <= .8:
                        break
                    cam, hu = moved, u
            else:
                hd = parts[subject.character]["head"]
                side = -1.0 if shoulder.origin[0] < subject.origin[0] else 1.0
                tx = _ots_aim_x(subject.origin[0], subject.origin[2], side, dist, hfov_t)
                ty = hd[1]
                eye = max(sh["head"][1], .5 * hd[1]) + .06 * s
        elif main and shot in CLOSE:
            hd = parts[main]["head"]
            tx, ty = hd[0], hd[1] - .05 * s
        elif main and shot in LOW_AIM and self._low(figs, main):
            # A reclining or lying subject: aim at the face, from a little above, so the face
            # sits mid-frame with room above it for lettering (p3 hit the rise limit).
            hd = parts[main]["head"]
            tx, ty = hd[0], hd[1]
            eye = hd[1] + .25 * s
        if cam is None:
            cam = Camera(np.array([tx, eye + up, dist + tz]), np.array([tx, ty, tz]), vfov)
            cam = self.check_angle(cam, s)
        shift = 0.0
        if search is not None:  # Phase 3: the lettered-layout search picks the camera move
            proj = Projector(cam, parts, [f.character for f in figs], aspect)
            rise, pull, shift = search(proj)
            cam = proj.camera(rise, pull, shift)
            if rise or pull != 1.0 or shift:
                self.notes.append(f"camera raised {rise:.2f} frame heights, pulled back "
                                  f"×{pull:.2f} and moved {shift:+.2f} frame widths sideways "
                                  "to keep faces clear of the lettering and in frame")
        elif hands or shoulder is not None:  # framed by rule: no letters to clear pre-Phase 3
            rise, pull = 0.0, 1.0
        else:
            cam, rise, pull = self.clear_letters(cam, blocking, parts, aspect)
        blocking.camera = CameraSpec(pos=_vec(cam.pos), target=_vec(cam.target), vfov=vfov,
                                     rise=_r(rise, 3), pull=_r(pull, 3), shift=_r(shift, 3))
        cam = camera_of(blocking)
        for f in blocking.figures:
            _measure(f, parts[f.character], scene, cam, aspect)
        blocking.notes = self.notes
        return blocking

    def _low(self, figs: list[BlockedFigure], main: str) -> bool:
        f = next((f for f in figs if f.character == main), None)
        return f is not None and f.body == "biped" and f.pose in LOW_POSES

    def letters(self) -> list[tuple[float, float, float, float]]:
        keep = {TextKind.SPEECH, TextKind.THOUGHT, TextKind.WHISPER, TextKind.SHOUT,
                TextKind.CAPTION, TextKind.DEVICE}
        return [(lp.box.x, lp.box.y, lp.box.w, lp.box.h) for lp in self.comp.letters
                if lp.kind in keep]

    def clear_letters(self, cam: Camera, blocking: Blocking, parts, aspect: float):
        """Raise and pull back the camera until the planned lettering clears every face
        (and every face stays in frame). The pre-art version of Phase 3's layout search."""
        letters = self.letters()
        figs = blocking.figures
        if not figs or Shot(self.panel.shot) in HANDS:
            return cam, 0.0, 1.0
        vis_h = 2 * math.tan(math.radians(cam.vfov) / 2) * float(cam.pos[2] - cam.target[2])
        best = None
        moves = sorted(((k, pull) for k in (0, .04, .08, .12, .16, .2, .25, .3)
                        for pull in (1.0, 1.1, 1.25)), key=lambda m: m[0] / .3 + (m[1] - 1) / .25)
        for k, pull in moves:
            c = cam.moved(up=k * vis_h, pull=pull)
            cost = 0.0
            for f in figs:
                hx, hy, depth = c.project(parts[f.character]["head"], aspect)
                r = parts[f.character]["head_r"] * c.scale_at(depth) * 1.2
                face = (hx - r / aspect, hy - r, 2 * r / aspect, 2.3 * r)
                cost += 10 * sum(_overlap(face, b) for b in letters) / max(face[2] * face[3], 1e-6)
                cost += 20 * max(0, -face[1]) + 20 * max(0, face[1] + face[3] - 1)
                cost += 20 * (max(0, -face[0]) + max(0, face[0] + face[2] - 1))
            total = cost + k + (pull - 1) * .5
            if best is None or total < best[0]:
                best = (total, c, k, pull, cost)
            if cost == 0:
                break
        _, c, k, pull, cost = best
        if k or pull != 1.0:
            self.notes.append(f"camera raised {k:.2f} frame heights and pulled back ×{pull:.2f} "
                              f"to keep faces clear of the lettering")
        if cost > 0:
            self.notes.append("lettering still overlaps a face or a face leaves the frame "
                              f"(cost {cost:.2f}); layout-first lettering (Phase 3) will fix this")
        return c, k, pull


def _overlap(a, b) -> float:
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return max(0.0, w) * max(0.0, h)


def _measure(f: BlockedFigure, part: dict, scene: Scene, cam: Camera, aspect: float) -> None:
    hx, hy, depth = cam.project(part["head"], aspect)
    f.head = Pt(x=_r(hx), y=_r(hy))
    f.head_r = _r(part["head_r"] * cam.scale_at(depth))
    wx, wy, _ = cam.project(part["l_wri"], aspect)
    f.hand = Pt(x=_r(wx), y=_r(wy))
    us, vs = [], []
    for c in scene.capsules:
        if c.tone != f.tone:
            continue
        for p in (c.a, c.b):
            u, v, d = cam.project(p, aspect)
            r = c.r * cam.scale_at(d)
            us += [u - r / aspect, u + r / aspect]
            vs += [v - r, v + r]
    for dm in scene.domes:  # a shell: its corners, cut at the floor
        if dm.tone != f.tone:
            continue
        rr = float(dm.radii.max())
        for dx in (-rr, rr):
            for dy in (0.0, float(dm.radii[1])):
                for dz in (-rr, rr):
                    u, v, _ = cam.project(dm.c + np.array([dx, dy, dz]), aspect)
                    us.append(u)
                    vs.append(v)
    if us:
        box = (min(us), min(vs), max(us), max(vs))
        f.in_frame = box[2] > 0 and box[0] < 1 and box[3] > 0 and box[1] < 1
        f.box = ScreenBox(x_min=_r(max(0, box[0]), 3), y_min=_r(max(0, box[1]), 3),
                          x_max=_r(min(1, box[2]), 3), y_max=_r(min(1, box[3]), 3))


class Projector:
    """Projects the panel's heads and hands for a camera move, without rendering (E16: the
    search tries hundreds of moves; the clay renders once, for the one chosen)."""

    def __init__(self, cam: Camera, parts: dict, order: list[str], aspect: float):
        self.base, self.parts, self.order, self.aspect = cam, parts, order, aspect
        dist = float(np.linalg.norm(cam.pos - cam.target))
        self.vis_h = 2 * math.tan(math.radians(cam.vfov) / 2) * dist
        self.vis_w = self.vis_h * aspect

    def camera(self, rise: float, pull: float, shift: float) -> Camera:
        return self.base.moved(up=rise * self.vis_h, pull=pull, side=shift * self.vis_w)

    def project(self, rise: float, pull: float, shift: float
                ) -> tuple[dict[str, tuple[float, float, float]], dict[str, tuple[float, float]]]:
        """{who: (u, v, head radius in frame heights)}, {who: hand (u, v)}; normalized."""
        c = self.camera(rise, pull, shift)
        heads, hands = {}, {}
        for who in self.order:
            p = self.parts[who]
            u, v, depth = c.project(p["head"], self.aspect)
            heads[who] = (u, v, p["head_r"] * c.scale_at(depth))
            hu, hv, _ = c.project(p["l_wri"], self.aspect)
            hands[who] = (hu, hv)
        return heads, hands


def _ots_aim_x(sx: float, sz: float, side: float, dist: float, hfov_t: float) -> float:
    """Over the shoulder, the camera aims a little toward the shoulder's side, so the subject
    sits in the far third of the frame."""
    return sx + side * .18 * hfov_t * (dist - sz)


def shoulder_of(panel: Panel, groups=frozenset()) -> str | None:
    """Whose shoulder an over-the-shoulder panel looks over: the listed character facing
    away or in the foreground; else, with two or more listed, the second (the first is the
    subject); alone, that character (the camera looks over them at their hands)."""
    if Shot(panel.shot) != Shot.OVER_THE_SHOULDER:
        return None
    chars = [c for c in panel.characters if c.character not in groups]
    for c in chars:
        if str(c.facing) == "away" or str(c.plane) == "foreground":
            return c.character
    if len(chars) >= 2:
        return chars[1].character
    return chars[0].character if chars else None


def plan_panel(panel: Panel, comp: PanelComposition, characters: dict[str, Character],
               groups: set[str] = frozenset(), set_: Set | None = None,
               lib: PoseLibrary | None = None, search=None) -> Blocking:
    """`search(projector) -> (rise, pull, shift)` chooses the camera move (Phase 3's
    lettered-layout search); without it the camera clears the composition's letters."""
    return _Builder(panel, comp, characters, set(groups), set_, lib or library()).build(search)


# --- from figures.yaml back to a scene --------------------------------------------------


def camera_of(b: Blocking) -> Camera:
    return Camera(np.array(b.camera.pos, float), np.array(b.camera.target, float), b.camera.vfov)


def scene_for(b: Blocking, lib: PoseLibrary | None = None, with_parts: bool = False):
    """The 3D scene for a blocking, from its data alone (deterministic)."""
    lib = lib or library()
    scene = Scene(wall_z=b.wall_z)
    parts: dict[str, dict] = {}
    for f in b.figures:
        origin = np.array(f.origin, float)
        if f.body == "quadruped":
            parts[f.character] = _quadruped(scene, f.height_m, f.length_m or 1.4 * f.height_m,
                                            origin, f.yaw, f.tone, f.pose, f.build)
        elif f.body == "group":
            joints = lib[f.pose].joints
            side = np.array([-math.sin(f.yaw), 0, math.cos(f.yaw)])
            spread = f.height_m * .55
            members = []
            for i in range(f.count):
                k = i - (f.count - 1) / 2
                scale = (0.75, 1.0, 0.6, 0.9, 0.7, 0.85)[i % 6]
                o = origin + side * k * spread + np.array([0, 0, -.15 * (i % 2) * f.height_m])
                members.append(_mannequin(scene, joints, f.height_m * scale, o, f.yaw, f.tone,
                                          f.build))
            mid = members[len(members) // 2]
            parts[f.character] = {"head": mid["head"], "head_r": _head_r(f) * f.height_m,
                                  "l_wri": mid["l_wri"]}
        else:
            joints = lib[f.pose].joints
            if f.mirror:
                joints = {k: (x, y, -z) for k, (x, y, z) in joints.items()}
            P = _mannequin(scene, joints, f.height_m, origin, f.yaw, f.tone, f.build)
            parts[f.character] = {"head": P["head"], "head_r": _head_r(f) * f.height_m,
                                  "l_wri": P["l_wri"]}
    for bx in b.boxes:
        c, half = np.array(bx.center, float), np.array(bx.half, float)
        if bx.shape == "trunk":  # an upright cylinder from the floor (a tree, a post, a stump)
            r = float(half[0])
            top = c + np.array([0, half[1] - r, 0])
            scene.capsules.append(Capsule(np.array([c[0], 0.0, c[2]]), top, r, PROP_TONE))
        elif bx.shape == "dome":  # a mound on the floor (a rock)
            scene.domes.append(Dome(c, half, bx.yaw or 0.0, 0.0, PROP_TONE))
        else:
            scene.boxes.append(BoxP(c, half, PROP_TONE, bx.yaw or 0.0))
    return (scene, parts) if with_parts else scene


def _head_r(f: BlockedFigure) -> float:
    return f.build.head / 2 if f.build is not None else .075


# --- portraits (the appendix's dossier pose strip) ----------------------------------------

PORTRAIT_YAW = 0.95  # turned three-quarters toward the camera, facing screen-right


def blocked_pose(character: Character, slug: str, stance: str, is_group: bool = False,
                 lib: PoseLibrary | None = None) -> tuple[str, str]:
    """(body plan, library pose) the blocking uses for a shot-list pose: the same mapping
    `plan_panel` applies, so a dossier shows the mannequin the panels were staged with."""
    lib = lib or library()
    body = body_plan(character, is_group)
    name = resolve(slug, stance, lib).name
    if body == "quadruped":
        return body, quadruped_pose(name, stance)
    return body, name


def portrait(character: Character, slug: str, stance: str, is_group: bool = False,
             width: int = 300, height: int = 400, lib: PoseLibrary | None = None) -> Blocking:
    """One character alone in one shot-list pose, framed head to toe from a fixed
    three-quarter camera: pure data, so its clay render is byte-reproducible."""
    lib = lib or library()
    body, pose = blocked_pose(character, slug, stance, is_group, lib)
    h = HUMAN_M * character.visual.relative_height
    fig = BlockedFigure(
        character=character.id, body=body, pose=pose, pose_slug=slug, height_m=_r(h),
        length_m=_r(max(1.4, character.visual.width_ratio) * h) if body == "quadruped" else None,
        origin=[0.0, 0.0, 0.0], yaw=PORTRAIT_YAW, tone=TONES[0],
        count=group_size(character) if body == "group" else 1,
        build=build_for(character, body))
    vfov = 30.0
    b = Blocking(panel=f"portrait-{character.id}-{pose}", width=width, height=height,
                 shot=str(Shot.MEDIUM), camera=CameraSpec(pos=[0, 0, 1], target=[0, 0, 0],
                                                          vfov=vfov),
                 light=[-.5, .8, .6], figures=[fig])
    b.boxes = seat_boxes([fig], lib)
    scene = scene_for(b, lib)
    pts = [p for c in scene.capsules for p in (c.a - c.r, c.a + c.r, c.b - c.r, c.b + c.r)]
    pts += [p for bx in scene.boxes for p in (bx.c - bx.half, bx.c + bx.half)]
    pts += [p for dm in scene.domes for p in (dm.c - dm.radii.max(), dm.c + dm.radii.max())]
    lo, hi = np.min(pts, axis=0), np.max(pts, axis=0)
    lo[1] = 0.0  # keep the feet on the floor in frame
    center = (lo + hi) / 2
    half_h, half_w, half_d = (hi - lo)[1] / 2, max(hi[0] - lo[0], hi[2] - lo[2]) / 2, \
        (hi - lo)[2] / 2
    t = math.tan(math.radians(vfov) / 2)
    dist = max(half_h / t, half_w / (t * width / height)) * 1.18 + half_d
    target = center
    pos = center + np.array([0.0, 0.08 * dist, dist])  # a touch above eye level
    b.camera = CameraSpec(pos=_vec(pos), target=_vec(target), vfov=vfov)
    return b
