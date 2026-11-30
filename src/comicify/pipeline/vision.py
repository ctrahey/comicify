"""The vision pass of a panel render: where are the faces, and is the finished panel right?

Two calls per render attempt, both through the project's LLM layer (cached by image
content, logged in the usage ledger like every other call):

    vision-faces   on the cleaned art: faces (who), screens, devices → boxes (0–1)
    vision-verify  on the finished, lettered panel: each cast member exactly once, extra
                   people, ghost balloons, stray lettering, tails pointing at speakers

"Is a face under lettering" is geometry (`lettering.postart.face_cover`); vision decides
it only for a cast member with no detected face (E16b). Ported from
`creativity-spike/faces.py` and `verify.py` (v6 wording).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, Field

from .. import prompting
from ..usage import Usage


class Region(BaseModel):
    kind: str = Field(description="'face', 'screen' or 'device'")
    who: str = Field(description="Which character (or device id); '' if unknown")
    x_min: float
    y_min: float
    x_max: float
    y_max: float


class Regions(BaseModel):
    regions: list[Region] = Field(description="Every visible face, screen and listed device.")


class CharacterCheck(BaseModel):
    who: str
    count: int = Field(description="How many times this character appears in the panel.")
    face_hidden_by_lettering: bool = Field(
        description="True if a speech balloon, caption box or sound effect covers any part of "
                    "this character's face (eyes, nose, mouth). Hair, ears or the top of the "
                    "head alone does not count.")
    members: int | None = Field(
        default=None, description="For a group (crowd) only: roughly how many of its members "
                                  "are drawn. Leave empty for a single character.")


class Check(BaseModel):
    characters: list[CharacterCheck]
    other_people: int = Field(description="People or animals drawn at character scale (as "
                                          "large as, or nearly as large as, the listed "
                                          "characters) who are none of the listed characters. "
                                          "Small distant figures in the background do not "
                                          "count here.")
    background_figures: int = Field(default=0, description="Small distant figures in the "
                                    "background, not counted above.")
    ghost_balloons: bool = Field(
        description="True if there are partial or doubled speech-balloon outlines, stray balloon "
                    "tails, or a second copy of a balloon, caption or sound effect peeking out from "
                    "behind the main lettering (a copy may be redrawn wider or reflowed, so only "
                    "a box edge or a few letters of a word show beside the real one).")
    stray_lettering: bool = Field(
        description="True if there is comic lettering (speech, captions, sound effects) other "
                    "than the crisp main balloons, captions and sound effects; text on screens, "
                    "papers and signs does not count.")
    misattributed: list[str] = Field(
        default_factory=list,
        description="For each listed line whose balloon tail points at the wrong character, "
                    "clearly at nobody, or whose balloon (or linked group of balloons) has no "
                    "tail at all although its speaker is visible, the first few words of the "
                    "line. Empty if every tail points at its speaker.")
    notes: str = Field(description="One short sentence on any problem; empty if none.")


class CheckScreen(Check):
    """Phase 4 (E17b v7): the same check, plus the screen's text, in the same call."""

    screen_legible: bool = Field(
        default=False, description="True if the device's screen is large and sharp enough to "
                                   "read its words.")
    screen_text: list[str] = Field(
        default_factory=list,
        description="Every legible word group written on the device screen in the art (title, "
                    "labels, values, buttons, notifications), copied exactly as drawn, letter "
                    "for letter, including any misspelling or repeated line; one item per line "
                    "or field. Not the comic's balloons or captions. Empty if none is legible.")
    screen_text_wrong: list[str] = Field(
        default_factory=list,
        description="Items of screen_text that are not plausible interface text for the "
                    "described screen: author notes, story narration, instructions, a purpose "
                    "statement, or words that belong to a different screen. Empty if all of it "
                    "is plausible interface text.")


class CheckCompositeScreen(CheckScreen):
    """A composited screen (its words pasted exactly by code): vision also says which listed
    words it can't see because something in front of the glass covers them, so code can
    tell a hand over the screen from wrong words."""

    screen_text_hidden: list[str] = Field(
        default_factory=list,
        description="Listed words of the screen that you cannot read because a hand, finger, "
                    "thumb or other object drawn in front of the screen covers them (wholly "
                    "or in part), copied as listed. Empty if nothing covers the screen.")


@dataclass(frozen=True)
class CastEntry:
    id: str
    description: str


@dataclass(frozen=True)
class Line:
    words: str  # the first few words
    who: str  # the speaker, described


class Vision(Protocol):
    def faces(self, image: bytes, cast: list[CastEntry], devices: list[CastEntry],
              second_look: list[str] = ()) -> tuple[list[Region], Usage]: ...

    def verify(self, image: bytes, cast: list[CastEntry], lines: list[Line],
               groups: list[list[str]], screen: dict | None = None) -> tuple[Check, Usage]:
        """`screen` (Phase 4): the panel's screen spec (`product_ui.spec_for_verify`); the same
        call then reads the screen and returns a `CheckScreen`."""


class LLMVision:
    """The production vision pass: two prompt stages through `LLM.vision`."""

    def __init__(self, llm):
        self.llm = llm

    def faces(self, image, cast, devices, second_look=()):
        p = prompting.render("vision-faces", cast=cast, devices=devices,
                             second_look=list(second_look))
        r = self.llm.vision(p, [(image, _media(image))], Regions)
        return r.output.regions, (Usage() if r.cached else r.usage)

    def verify(self, image, cast, lines, groups, screen=None):
        p = prompting.render("vision-verify", cast=cast, lines=lines, groups=groups,
                             screen=screen)
        r = self.llm.vision(p, [(image, _media(image))], check_type(screen))
        return r.output, (Usage() if r.cached else r.usage)


def check_type(screen: dict | None) -> type[Check]:
    if not screen:
        return Check
    return CheckCompositeScreen if screen.get("composite") else CheckScreen


def vision_version() -> str:
    return f"faces@v{prompting.version('vision-faces')}+verify@v{prompting.version('vision-verify')}"


def _media(data: bytes) -> str:
    return "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"


def _key(who: str | None) -> str:
    """A cast id as vision may echo it: 'Ada' or ' ada ' for `ada` (a vision answer naming
    the character by its capitalized id failed four panels as missing)."""
    return (who or "").strip().casefold()


def _same(a: str | None, b: str | None) -> bool:
    return _key(a) == _key(b)


def face_covered(c: Check, who: str, cover: dict[str, float | None]) -> bool:
    from ..lettering.postart import FACE_COVER_MAX
    if cover.get(who) is not None:
        return cover[who] > FACE_COVER_MAX
    x = next((x for x in c.characters if _same(x.who, who)), None)
    return bool(x and x.face_hidden_by_lettering)


def problems(c: Check, cast: list[str], cover: dict[str, float | None],
             partial: set[str] = frozenset()) -> list[str]:
    """Everything that fails a panel; geometry decides face coverage where it can.
    `partial`: characters the shot list shows only in part (a wrist in an insert): not
    finding them isn't a failure, two of them still is."""
    out = []
    by = {_key(x.who): x for x in c.characters}
    for w in cast:
        x = by.get(_key(w))
        if (not x or x.count == 0) and w in partial:
            continue
        if not x or x.count == 0:
            out.append(f"{w} missing")
        elif x.count > 1:
            out.append(f"{w} ×{x.count}")
        if face_covered(c, w, cover):
            geo = cover.get(w) is not None
            out.append(f"{w} face covered" + (f" ({cover[w]:.0%} geom)" if geo else " (vision)"))
    if c.other_people:
        out.append(f"+{c.other_people} extra people")
    if c.ghost_balloons:
        out.append("ghost balloons")
    if c.stray_lettering:
        out.append("stray lettering")
    if c.misattributed:
        out.append("tail to wrong speaker: " + "; ".join(c.misattributed)[:80])
    return out
