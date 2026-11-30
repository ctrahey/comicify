"""Layout-first lettering: the lettered layout of a panel, and the post-art check.

    assets/blocking/<panel>/layout.yaml     PanelLayout: every letter placed against the 3D
                                            blocking's projected heads (code, free)
    assets/<look>/panels/<panel>.check.yaml PanelCheck: the render attempts, their vision and
                                            geometric checks, and the final letters

Coordinates are panel pixels at the page's 1080p reference size (`width` × `height`),
origin at the panel's top-left; compose scales them to the panel's page box.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .base import Model

Box4 = list[float]  # x0, y0, x1, y1


class Letter(Model):
    id: str = Field(description="Utterance id for balloons; t<index> for captions and SFX.")
    kind: Literal["balloon", "caption", "sfx"]
    text_index: int
    text: str
    speaker: str | None = None
    delivery: str = "speech"  # speech | thought | whisper | shout | device | caption | sfx
    side: Literal["left", "right"] | None = None
    source: str | None = None  # on-panel | off-panel | device
    box: Box4
    lines: list[str] = Field(default_factory=list, description="Reference wrap (input drawing).")
    links_to: str | None = None
    tail_to: list[float] | None = None
    tail_style: str | None = Field(default=None, description="Override chosen after the art.")
    tail_why: str | None = None
    aimed: bool = False  # tail aimed at the speaker as drawn (post-art)
    surrogate: list[float] | None = Field(default=None,
                                          description="Floating device badge: cx, cy, r.")
    surrogate_why: list[str] = Field(default_factory=list)
    size_px: float | None = None  # SFX glyph size (reference font)
    moved: dict | None = None  # post-art moves (SFX re-placement, balloon nudge)


class PlannedFace(Model):
    who: str
    cx: float
    cy: float
    r: float
    stand_in: bool = False  # no figure in the blocking: the shot list's placement
    box: list[float] | None = None  # a fixed keep-clear box instead of a head (a device, Phase 4)


class CameraMove(Model):
    rise: float = 0.0  # frame heights
    pull: float = 1.0
    shift: float = 0.0  # frame widths (positive: camera moves right, figures move left)


class PanelLayout(Model):
    panel: str
    version: int
    width: float
    height: float
    shot: str
    move: CameraMove = Field(default_factory=CameraMove)
    framed: Literal["all", "main", "speakers", "exempt", "none"] = "all"
    anchor: str | None = None
    wrap: float = 0.4
    step: float = 0.62
    planned_overlap: float = 0.0
    faces: list[PlannedFace] = Field(default_factory=list)
    hands: dict[str, list[float]] = Field(default_factory=dict)
    letters: list[Letter] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @property
    def has_lettering(self) -> bool:
        return bool(self.letters)


class Attempt(Model):
    n: int = Field(description="Take number, unique across the panel's re-rolls: roll r's "
                               "attempts are r*3+1 … r*3+3.")
    render: str | None = None  # project-relative: the raw render (still lettered)
    clean: str | None = None  # the render with the model's lettering removed
    screen: str | None = None  # `clean` with the exact screen composited in (Phase 4 inserts)
    window: Box4 | None = None  # crop of `clean` registered to the layout (clean px)
    registration: float | None = None  # balloon-shape IoU: layout adherence
    faces: dict[str, Box4] = Field(default_factory=dict)  # drawn faces, panel px
    face_cover: dict[str, float | None] = Field(default_factory=dict)
    vision: dict = Field(default_factory=dict)  # the verify call's verdict
    problems: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    passed: bool = False
    error: str | None = None
    letters: list[Letter] = Field(default_factory=list)  # final letters for this attempt
    group_counts: dict[str, int] = Field(default_factory=dict)  # crowd members as drawn
    warnings: list[str] = Field(default_factory=list)  # reported, never failed (crowd size)


class PanelCheck(Model):
    panel: str
    status: Literal["pass", "flagged"]
    chosen: int
    art: str = Field(description="Project-relative path of the chosen cleaned render.")
    window: Box4
    width: float
    height: float
    letters: list[Letter]
    note: str | None = Field(default=None, description="Why the panel is flagged, for the author.")
    attempts: list[Attempt]
    roll: int = Field(default=0, description="Re-rolls so far (`--force panel-render:<id>`).")
    request: str | None = Field(default=None, description="Digest of the image request "
                                "(model, args, input images) these takes were drawn from.")
    picked: bool = Field(default=False, description="The author picked this take "
                         "(`comicify take`) rather than the render loop.")
    earlier: list[Attempt] = Field(default_factory=list,
                                   description="Takes from earlier rolls, kept to pick back.")

    def take(self, n: int) -> Attempt | None:
        return next((a for a in [*self.attempts, *self.earlier] if a.n == n), None)
