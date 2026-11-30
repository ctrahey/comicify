"""A deliberately crude 3D scene for staging: capsule mannequins, boxes, floor, wall.

No Blender: a small numpy ray-marcher over signed distance fields, so blocking is
deterministic, dependency-light and runs anywhere the CLI runs (ported from
`creativity-spike/blocking3d.py`). The camera looks down -Z: +X is screen-right,
+Y up, +Z toward the camera.
"""

from __future__ import annotations

import io
import math
from dataclasses import dataclass, field

import numpy as np

FLOOR_TONE = 0.78
WALL_TONE = 0.88
SKY = 0.97


@dataclass
class Capsule:
    a: np.ndarray
    b: np.ndarray
    r: float
    tone: float


@dataclass
class BoxP:
    c: np.ndarray
    half: np.ndarray
    tone: float
    yaw: float = 0.0  # radians about +Y; `half` is along (cos yaw, 0, sin yaw), Y, the side


@dataclass
class Dome:
    """An ellipsoid turned by `yaw` and cut flat below `cut` (world Y): a shell, a rock."""
    c: np.ndarray
    radii: np.ndarray  # along the facing, up, and the side
    yaw: float
    cut: float
    tone: float


@dataclass
class Scene:
    capsules: list[Capsule] = field(default_factory=list)
    boxes: list[BoxP] = field(default_factory=list)
    domes: list[Dome] = field(default_factory=list)
    wall_z: float | None = None
    floor: bool = True


@dataclass(frozen=True)
class Camera:
    pos: np.ndarray
    target: np.ndarray
    vfov: float  # degrees
    roll: float = 0.0  # degrees

    def basis(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        f = self.target - self.pos
        f = f / np.linalg.norm(f)
        r = np.cross(f, [0.0, 1.0, 0.0])
        r = r / np.linalg.norm(r)
        u = np.cross(r, f)
        if self.roll:
            a = math.radians(self.roll)
            r, u = r * math.cos(a) + u * math.sin(a), u * math.cos(a) - r * math.sin(a)
        return f, r, u

    def moved(self, up: float = 0.0, pull: float = 1.0, side: float = 0.0) -> Camera:
        """Raise the camera and its aim (the subject drops in frame), move it sideways
        (`side` metres to the right: the subject moves left in frame), then pull back."""
        lift = np.array([0.0, up, 0.0])
        if side:
            f = self.target - self.pos
            r = np.cross(f, [0.0, 1.0, 0.0])
            lift = lift + r / np.linalg.norm(r) * side
        target = self.target + lift
        pos = target + (self.pos + lift - target) * pull
        return Camera(pos, target, self.vfov, self.roll)

    def rays(self, w: int, h: int) -> np.ndarray:
        f, r, u = self.basis()
        t = math.tan(math.radians(self.vfov) / 2)
        ys, xs = np.mgrid[0:h, 0:w]
        sx = (2 * (xs + .5) / w - 1) * t * w / h
        sy = (1 - 2 * (ys + .5) / h) * t
        d = f[None] + sx.reshape(-1, 1) * r[None] + sy.reshape(-1, 1) * u[None]
        return d / np.linalg.norm(d, axis=1, keepdims=True)

    def project(self, p: np.ndarray, aspect: float) -> tuple[float, float, float]:
        """World point → (u, v) in 0..1 of the frame (v down) and its depth."""
        f, r, u = self.basis()
        d = np.asarray(p, float) - self.pos
        z = float(d @ f)
        t = math.tan(math.radians(self.vfov) / 2)
        z_ = max(z, 1e-6)
        sx = float(d @ r) / z_ / (t * aspect)
        sy = float(d @ u) / z_ / t
        return (sx + 1) / 2, (1 - sy) / 2, z

    def scale_at(self, depth: float) -> float:
        """Frame heights per metre at a given depth."""
        return 1.0 / (2 * math.tan(math.radians(self.vfov) / 2) * max(depth, 1e-6))


# --- signed distances -------------------------------------------------------------------


def _sd_capsule(p, a, b, r):
    pa, ba = p - a, b - a
    h = np.clip((pa @ ba) / (ba @ ba + 1e-9), 0, 1)
    return np.linalg.norm(pa - h[:, None] * ba, axis=1) - r


def _local(p, c, yaw):
    """World points → a frame centred on `c`, turned by `yaw` about +Y."""
    d = p - c
    if not yaw:
        return d
    f = np.array([math.cos(yaw), 0.0, math.sin(yaw)])
    s = np.array([-f[2], 0.0, f[0]])
    return np.stack([d @ f, d[:, 1], d @ s], axis=1)


def _sd_box(p, c, half, yaw=0.0):
    q = np.abs(_local(p, c, yaw)) - half
    return np.linalg.norm(np.maximum(q, 0), axis=1) + np.minimum(q.max(axis=1), 0) - 0.01


def _sd_dome(p, dm: Dome):
    q = _local(p, dm.c, dm.yaw)
    k0 = np.linalg.norm(q / dm.radii, axis=1)
    k1 = np.linalg.norm(q / (dm.radii * dm.radii), axis=1)
    d = k0 * (k0 - 1) / (k1 + 1e-9)
    return np.maximum(d, dm.cut - p[:, 1])


def _smin(a, b, k=0.025):
    h = np.clip(0.5 + 0.5 * (b - a) / k, 0, 1)
    return b * (1 - h) + a * h - k * h * (1 - h)


BOUND_SLACK = 0.05  # m: beyond this from a figure's bounding sphere, the sphere stands in


def _figures(scene: Scene) -> list[tuple[float, list[Capsule], np.ndarray, float]]:
    """Capsules grouped per figure (same tone), each with a bounding sphere."""
    by_tone: dict[float, list[Capsule]] = {}
    for c in scene.capsules:
        by_tone.setdefault(c.tone, []).append(c)
    out = []
    for tone, caps in by_tone.items():
        pts = np.array([p for c in caps for p in (c.a, c.b)])
        center = pts.mean(axis=0)
        radius = max(float(np.linalg.norm(p - center)) + c.r
                     for c in caps for p in (c.a, c.b)) + 0.03
        out.append((tone, caps, center, radius))
    return out


def sdf(scene: Scene, p: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    d = np.full(len(p), 1e3)
    tone = np.zeros(len(p))
    parts = []
    for t, caps, center, radius in _figures(scene):
        # Far from the figure, the distance to its bounding sphere is a safe lower bound
        # (no hit can be declared there); only nearby points pay for every capsule.
        v = np.linalg.norm(p - center, axis=1) - radius
        near = np.nonzero(v < BOUND_SLACK)[0]
        if len(near):
            q = p[near]
            g = None
            for c in caps:  # smooth union per figure so joints read as bodies
                dc = _sd_capsule(q, c.a, c.b, c.r)
                g = dc if g is None else _smin(g, dc)
            v[near] = g
        parts.append((v, t))
    parts += [(_sd_box(p, b.c, b.half, b.yaw), b.tone) for b in scene.boxes]
    parts += [(_sd_dome(p, dm), dm.tone) for dm in scene.domes]
    if scene.floor:
        parts.append((p[:, 1], FLOOR_TONE))
    if scene.wall_z is not None:
        parts.append((p[:, 2] - scene.wall_z, WALL_TONE))
    for v, t in parts:
        m = v < d
        d[m], tone[m] = v[m], t
    return d, tone


# --- rendering ----------------------------------------------------------------------------


@dataclass
class Render:
    clay: np.ndarray  # h×w uint8, shaded gray
    depth: np.ndarray  # h×w uint8, near = white
    tone: np.ndarray  # h×w float, the object tone hit per pixel (-1 = nothing)


def render(scene: Scene, cam: Camera, w: int, h: int,
           light: tuple[float, float, float] = (-.5, .8, .6), steps: int = 90) -> Render:
    o = np.repeat(cam.pos[None], w * h, 0).astype(float)
    d = cam.rays(w, h)
    t = np.zeros(w * h)
    hit = np.zeros(w * h, bool)
    tone = np.zeros(w * h)
    alive = np.ones(w * h, bool)
    for _ in range(steps):
        idx = np.nonzero(alive)[0]
        if not len(idx):
            break
        p = o[idx] + d[idx] * t[idx, None]
        dist, tn = sdf(scene, p)
        done = dist < 0.002
        hit[idx[done]] = True
        tone[idx[done]] = tn[done]
        t[idx] += np.maximum(dist, 0.002) * 0.9
        alive[idx[done | (t[idx] > 40)]] = False
    if scene.floor:  # far floor the march didn't reach: intersect the plane exactly
        miss = np.nonzero(~hit & (d[:, 1] < -1e-4))[0]
        tf = -o[miss, 1] / d[miss, 1]
        ok = tf < 200
        t[miss[ok]] = tf[ok]
        hit[miss[ok]] = True
        tone[miss[ok]] = FLOOR_TONE
    p = o + d * t[:, None]
    hi = np.nonzero(hit)[0]
    shade = np.full(w * h, SKY)
    depth = np.zeros(w * h)
    if len(hi):
        e = 0.003
        n = np.zeros((len(hi), 3))
        for k in range(3):
            dv = np.zeros(3)
            dv[k] = e
            n[:, k] = sdf(scene, p[hi] + dv)[0] - sdf(scene, p[hi] - dv)[0]
        n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-9
        L = np.array(light, float)
        L /= np.linalg.norm(L)
        lam = np.clip(n @ L, 0, 1)
        shade[hi] = tone[hi] * (0.45 + 0.65 * lam)
        near, far = t[hi].min(), np.percentile(t[hi], 98)
        depth[hi] = np.clip(1 - (t[hi] - near) / (far - near + 1e-6), 0, 1)
    to8 = lambda a: np.round(np.clip(a, 0, 1) * 255).astype(np.uint8).reshape(h, w)  # noqa: E731
    return Render(to8(shade), to8(depth), np.where(hit, tone, -1.0).reshape(h, w))


def png_bytes(gray: np.ndarray) -> bytes:
    """A gray array as RGB PNG bytes (deterministic: no timestamps or metadata)."""
    from PIL import Image
    buf = io.BytesIO()
    Image.fromarray(gray, "L").convert("RGB").save(buf, format="PNG", optimize=False)
    return buf.getvalue()
