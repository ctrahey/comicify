"""Body types: mannequin proportions read from a character's visual description (code, free).

A `Build` is stored with each blocked figure in `figures.yaml`, so the clay depends only
on that file. No build (None) is the default adult mannequin, unchanged since Phase 1.

    build_for(hare)      → Build(kind="tall cartoon, long ears", head=.29, ..., ears=.27)
    build_for(tortoise)  → Build(kind="shell", shell=True, head=.36)
    build_for(person)    → None

Bipeds: the head size comes from the proportions ("3.5 heads tall", "head about one
third of height", "big head", a child), the body below the neck shrinks to fit, and
"tall/lanky" or "stocky/stout" set the width and limb girth. Long-eared species (hare,
rabbit, donkey…) get ears the lettering keeps clear of. Phase 1–3 learned that the image
model draws a cartoon animal with its sheet's proportions (a 1/3-height head, ears), not
the mannequin's, so faces ended up under balloons planned against a human-sized head.

Quadrupeds: a shell (tortoise, turtle) is a dome on stubby legs with the head on a short
neck; every quadruped stands, walks, runs, sits, lies or raises a front paw
(`quadruped_pose`).
"""

from __future__ import annotations

import re

from ..models.base import Model
from ..models.cast import Character

HUMAN_HEAD = .15  # head diameter ÷ height of the default mannequin (BONES' head radius .075)
HEAD_RANGE = (.12, .4)
WORD_NUMBERS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
FRACTIONS = {"half": 2, "third": 3, "quarter": 4, "fourth": 4, "fifth": 5}

HEADS_TALL = re.compile(r"(\d+(?:\.\d+)?|" + "|".join(WORD_NUMBERS) + r")(?:\s*(?:-|–|to)\s*"
                        r"\d+(?:\.\d+)?)?\s*heads?\s+(?:tall|high)")
HEAD_FRACTION = re.compile(r"head[^.;]{0,30}?\b(?:one|a)\s+(half|third|quarter|fourth|fifth)\s+"
                           r"of\s+(?:the\s+|its\s+|his\s+|her\s+|their\s+)?(?:total\s+|body\s+)?"
                           r"height")
BIG_HEAD = ("big head", "large head", "oversized head", "huge head", "chibi", "bobblehead")
CHILD = ("child", "kid", "toddler", "baby", "infant")
TALL = ("tall", "lanky", "long-limbed", "slender", "willowy", "wiry", "gangly", "skinny")
STOCKY = ("stocky", "stout", "chubby", "plump", "burly", "heavyset", "portly", "pudgy",
          "barrel-chested", "broad-shouldered", "thickset", "rotund", "squat")
LONG_EARS = ("hare", "rabbit", "bunny", "jackrabbit", "donkey", "kangaroo", "jackalope")
POINTED_EARS = ("fox", "cat", "kitten", "wolf", "lynx", "coyote", "jackal", "bat", "elf")
SHELLS = ("tortoise", "turtle", "terrapin")


class Build(Model):
    """A figure's proportions. Ratios are of the figure's height (feet to the top of the
    head; ears stand above it)."""

    kind: str  # a label for notes and dossier captions, e.g. "tall cartoon, long ears"
    head: float = HUMAN_HEAD  # head diameter
    width: float = 1.0  # shoulder and hip spread
    girth: float = 1.0  # limb and torso thickness
    ears: float = 0.0  # ear length (0: no ears drawn)
    shell: bool = False  # quadrupeds: a dome shell on stubby legs (tortoise, turtle)


def _words(text: str, words) -> bool:
    return any(re.search(r"\b" + re.escape(w) + r"\b", text) for w in words)


def _num(s: str) -> float:
    return float(WORD_NUMBERS.get(s, s))


def head_ratio(text: str) -> float | None:
    """The head's share of the height, if the description states one."""
    if m := HEADS_TALL.search(text):
        n = _num(m.group(1))
        if n > 0:
            return 1 / n
    if m := HEAD_FRACTION.search(text):
        return 1 / FRACTIONS[m.group(1)]
    return None


def ear_ratio(text: str, species: str, head: float) -> float:
    if _words(species, LONG_EARS):
        k = 1.0
        if re.search(r"ears?[^.;]{0,40}(?:twice|double)", text):
            k = 1.6
        elif re.search(r"ears?[^.;]{0,40}(?:nearly|almost)\s+as\s+long\s+as\s+(?:the|its|his|"
                       r"her)\s+head", text):
            k = .9
        return round(head * k, 4)
    if _words(species, POINTED_EARS):
        return round(head * .35, 4)
    return 0.0


def build_for(character: Character, body: str) -> Build | None:
    """The figure's build from its visual description; None for the default mannequin."""
    v = character.visual
    species = v.species.lower()
    text = f"{v.species} {v.silhouette} {v.proportions}".lower()
    shape = HEADS_TALL.sub(" ", f"{v.silhouette} {v.proportions}".lower())  # not "heads tall"
    kind: list[str] = []
    stated = head_ratio(text)
    if body == "quadruped":
        shell = _words(species, SHELLS) or bool(re.search(r"\b(?:dome|domed)\s+shell", text))
        small = re.search(r"\bsmall\s+(?:\w+\s+)?head", text)
        head = min(.36, max(.2, stated)) if stated else (.26 if small else .36)
        ears = ear_ratio(text, species, .3)
        if not shell and not ears:
            return None
        if shell:
            kind.append("shell")
        if ears:
            kind.append("long ears" if _words(species, LONG_EARS) else "pointed ears")
        return Build(kind=", ".join(kind), head=round(head, 4), ears=ears, shell=shell)
    head = HUMAN_HEAD
    if stated is not None:
        head = stated
    elif _words(text, BIG_HEAD):
        head = .25
    elif _words(text, CHILD):
        head = .2
    head = min(HEAD_RANGE[1], max(HEAD_RANGE[0], head))
    if _words(text, CHILD):
        kind.append("child")
    width = girth = 1.0
    if _words(shape, STOCKY):
        width, girth = 1.2, 1.35
        kind.append("stocky")
    elif _words(shape, TALL):
        width, girth = .92, .82
        kind.append("tall")
    if abs(head - HUMAN_HEAD) > .02 and "child" not in kind:
        kind.append("cartoon")
    ears = 0.0 if body == "group" else ear_ratio(text, species, head)
    label = [" ".join(kind)] if kind else []
    if ears:
        label.append("long ears" if _words(species, LONG_EARS) else "pointed ears")
    if not label:
        return None
    return Build(kind=", ".join(label), head=round(head, 4), width=width, girth=girth,
                 ears=ears)


# --- quadruped poses -------------------------------------------------------------------

QUADRUPED_POSES = ("quadruped", "quadruped-walking", "quadruped-running", "quadruped-sitting",
                   "quadruped-lying", "quadruped-waving")
_QUAD = {"lying": "quadruped-lying", "reclining": "quadruped-lying",
         "reclining-wrist": "quadruped-lying",
         "walking": "quadruped-walking", "walking-on-call": "quadruped-walking",
         "running": "quadruped-running", "stumbling": "quadruped-running",
         "waving": "quadruped-waving", "cheering": "quadruped-waving",
         "standing-pointing": "quadruped-waving", "standing-wrist-up": "quadruped-waving"}


def quadruped_pose(library_pose: str, stance: str) -> str:
    """A biped library pose → the quadruped pose that reads the same: lying and reclining
    lie down, walks walk, runs run, seated and crouched poses sit, a raised arm (waving,
    cheering, pointing, a watch) raises a front paw, the rest stand."""
    if library_pose in _QUAD:
        return _QUAD[library_pose]
    if stance in ("sitting", "crouching") or library_pose.startswith(("sitting", "crouch")):
        return "quadruped-sitting"
    return "quadruped"
