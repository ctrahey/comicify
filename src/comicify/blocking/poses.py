"""The named pose library (`poses.yaml`) and how free-text shot-list poses map onto it.

    resolve("sprinting-while-tapping-watch", "standing") → PoseMatch("running", how="keyword")
    resolve("moonwalking", "standing")                    → PoseMatch("standing", how="fallback")

A slug that names a library pose is used as is. Otherwise its words are matched
against each pose's keywords (the longest keyword wins; a pose of the shot list's
stance wins ties). A slug that matches nothing falls back to its stance's default
pose, and the blocking stage reports it in the panel's notes.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path

from .. import yamlio

POSES_FILE = Path(__file__).parent / "poses.yaml"
JOINTS = ("head", "neck", "pelvis", "l_sho", "l_elb", "l_wri", "r_sho", "r_elb", "r_wri",
          "l_hip", "l_knee", "l_ank", "r_hip", "r_knee", "r_ank")

Joints = dict[str, tuple[float, float, float]]


@dataclass(frozen=True)
class Pose:
    name: str
    stance: str
    description: str
    keywords: tuple[str, ...]
    joints: Joints
    raised: str | None = None  # "l": the raised arm goes to the side away from the camera


@dataclass(frozen=True)
class PoseLibrary:
    poses: dict[str, Pose]
    defaults: dict[str, str]  # stance → pose

    def __getitem__(self, name: str) -> Pose:
        return self.poses[name]

    def names(self) -> list[str]:
        return list(self.poses)


@dataclass(frozen=True)
class PoseMatch:
    name: str
    how: str  # "exact" | "keyword" | "fallback"
    keyword: str | None = None

    def note(self, character: str, slug: str) -> str | None:
        if self.how == "keyword":
            return f"{character}: pose {slug!r} blocked as {self.name!r} (matched {self.keyword!r})"
        if self.how == "fallback":
            return (f"{character}: unknown pose {slug!r}; blocked as {self.name!r} "
                    f"(the default for its stance)")
        return None


@cache
def library(path: Path = POSES_FILE) -> PoseLibrary:
    data = yamlio.loads(path.read_text(encoding="utf-8"))
    raw = data["poses"]
    poses: dict[str, Pose] = {}

    def build(name: str) -> Pose:
        if name in poses:
            return poses[name]
        spec = raw[name]
        joints: Joints = dict(build(spec["base"]).joints) if spec.get("base") else {}
        joints.update({k: tuple(float(c) for c in v) for k, v in spec["joints"].items()})
        missing = [j for j in JOINTS if j not in joints]
        if missing:
            raise ValueError(f"pose {name!r} is missing joints {missing}")
        poses[name] = Pose(name, spec["stance"], spec.get("description", ""),
                           tuple(spec.get("keywords", [])), joints, spec.get("raised"))
        return poses[name]

    for name in raw:
        build(name)
    ordered = {name: poses[name] for name in raw}  # file order, for stable tie-breaks
    return PoseLibrary(ordered, dict(data["defaults"]))


def _matches(keyword: str, slug: str, tokens: list[str]) -> bool:
    if "+" in keyword:  # every part must match: "reclin+watch"
        return all(_matches(k, slug, tokens) for k in keyword.split("+"))
    if "-" in keyword:
        return keyword in slug
    return any(t.startswith(keyword) for t in tokens)


def resolve(slug: str, stance: str, lib: PoseLibrary | None = None) -> PoseMatch:
    lib = lib or library()
    slug = (slug or "").strip().lower()
    stance = str(stance or "standing")
    if slug in lib.poses:
        return PoseMatch(slug, "exact")
    tokens = [t for t in slug.replace("_", "-").split("-") if t]
    best: tuple[int, int, int, str, str] | None = None
    for order, pose in enumerate(lib.poses.values()):
        for kw in pose.keywords:
            if _matches(kw, slug, tokens):
                # longest keyword first, then the shot list's stance, then file order
                score = (len(kw.replace("+", "")), int(pose.stance == stance), -order,
                         pose.name, kw)
                if best is None or score[:3] > best[:3]:
                    best = score
    if best is not None:
        return PoseMatch(best[3], "keyword", best[4])
    return PoseMatch(lib.defaults.get(stance, lib.defaults["standing"]), "fallback")


def vocabulary(lib: PoseLibrary | None = None) -> list[dict[str, str]]:
    """The library as the shot-list prompt sees it: name, stance, description."""
    lib = lib or library()
    return [{"pose": p.name, "stance": p.stance, "description": p.description}
            for p in lib.poses.values()]
