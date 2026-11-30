"""Set furniture: what a figure sits on, leans against or works at, from the set (code, free).

A set may list `furniture` (`sets/<id>.yaml`); without it, the set's `landmarks` are read
for furniture words ("the big shady oak beside the path" → a tree), in the same order of
fit the prompt compiler names placeholders with, so the clay shows the thing the prompt
names. With neither, the blocking keeps Phase 1's generic boxes.

    pick(set_, "backrest") → Furniture(name="the big shady oak beside the path", kind="tree")

Each kind has the roles it can play, a shape for the clay and a size in metres for a
1.75 m figure (scaled to the figure using it).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..models.scenery import Furniture, Set


@dataclass(frozen=True)
class Kind:
    roles: tuple[str, ...]  # seat | backrest | surface | vehicle
    shape: str  # box | trunk (an upright cylinder) | dome (a rounded mound)
    size: tuple[float, float, float]  # width (across the user), height, depth; metres


KINDS: dict[str, Kind] = {
    "bench": Kind(("seat", "backrest"), "box", (1.3, .45, .45)),
    "chair": Kind(("seat", "backrest"), "box", (.5, .45, .5)),
    "stool": Kind(("seat",), "trunk", (.4, .6, .4)),
    "sofa": Kind(("seat", "backrest"), "box", (1.8, .42, .8)),
    "log": Kind(("seat", "backrest"), "box", (1.6, .4, .4)),
    "stump": Kind(("seat", "backrest"), "trunk", (.55, .45, .55)),
    "rock": Kind(("seat", "backrest"), "dome", (1.1, .6, .9)),
    "ledge": Kind(("seat",), "box", (1.2, .45, .45)),
    "wall": Kind(("backrest", "seat"), "box", (2.0, .9, .3)),
    "tree": Kind(("backrest",), "trunk", (.5, 3.2, .5)),
    "post": Kind(("backrest",), "trunk", (.2, 1.4, .2)),
    "desk": Kind(("surface",), "box", (1.2, .75, .65)),
    "counter": Kind(("surface",), "box", (1.6, .95, .55)),
    "vehicle": Kind(("vehicle", "seat"), "box", (1.6, .95, 1.0)),
}

# Landmark words → kind, per role in order of fit (the compiler's PLACEHOLDER_WORDS order).
ROLE_WORDS: dict[str, tuple[tuple[str, str], ...]] = {
    "seat": (("bench", "bench"), ("chair", "chair"), ("stool", "stool"), ("log", "log"),
             ("stump", "stump"), ("rock", "rock"), ("boulder", "rock"), ("sofa", "sofa"),
             ("couch", "sofa"), ("seat", "chair"), ("step", "ledge"), ("crate", "ledge"),
             ("wall", "wall"), ("ledge", "ledge")),
    "backrest": (("tree", "tree"), ("oak", "tree"), ("trunk", "tree"), ("rock", "rock"),
                 ("boulder", "rock"), ("wall", "wall"), ("fence", "wall"), ("post", "post"),
                 ("stump", "stump"), ("log", "log"), ("sofa", "sofa"), ("couch", "sofa"),
                 ("chair", "chair"), ("bench", "bench"), ("pillar", "post"),
                 ("column", "post"), ("door", "wall")),
    "surface": (("desk", "desk"), ("table", "desk"), ("workbench", "desk"),
                ("counter", "counter"), ("register", "counter"), ("kiosk", "counter"),
                ("bar", "counter")),
    "vehicle": (("car", "vehicle"), ("cab", "vehicle"), ("taxi", "vehicle"),
                ("truck", "vehicle"), ("van", "vehicle"), ("bus", "vehicle"),
                ("cart", "vehicle"), ("wagon", "vehicle")),
}
SURFACE_POSES = ("sitting-typing",)
SURFACE_WORDS = ("desk", "counter", "table", "register", "typ", "keyboard", "laptop")
VEHICLE_WORDS = ("driv", "car", "cab", "taxi", "steer")


def kind_of(f: Furniture) -> Kind | None:
    return KINDS.get(f.kind)


def pick(set_: Set | None, role: str) -> Furniture | None:
    """The set's furniture that best plays `role`: its own list first, then its landmarks."""
    if set_ is None:
        return None
    for f in set_.furniture:
        k = kind_of(f)
        if k and role in k.roles:
            return f
    for word, kind in ROLE_WORDS.get(role, ()):
        for lm in set_.landmarks:
            if re.search(r"\b" + word + r"(?:s|es)?\b", lm.lower()):
                return Furniture(name=lm.strip().rstrip("."), kind=kind)
    return None


def size_of(f: Furniture) -> tuple[float, float, float]:
    if f.size:
        return tuple(float(x) for x in f.size)
    return KINDS[f.kind].size
