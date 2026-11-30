"""The subject product: the thing the comic is about.

This is where product-development domain awareness lives. Features carry the
rules that make them work; screens describe the (deliberately abstracted) UI
the story needs to show.
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import Field, model_validator

from .base import Artifact, Model, Slug


class ScreenElementKind(StrEnum):
    TEXT = "text"
    HEADLINE = "headline"
    ICON = "icon"
    BUTTON = "button"
    GAUGE = "gauge"  # progress / meter / dial
    LIST = "list"
    NOTIFICATION = "notification"
    IMAGE = "image"  # placeholder image region
    MAP = "map"
    CHART = "chart"


class Tone(StrEnum):
    NEUTRAL = "neutral"
    POSITIVE = "positive"  # approve, confirm, success (green)
    NEGATIVE = "negative"  # deny, delete, error (red)
    ACCENT = "accent"  # the product's primary action


# A trailing parenthetical of two or more words with lowercase letters is an author note,
# not screen text: "12 Elm St (only open)" (E17b). "(USD)" or "(2)" stay on the screen.
_NOTE = re.compile(r"^(?P<text>.*\S)\s*\((?P<note>[^()]*[a-z]{2,}[^()]*\s[^()]*)\)\s*$")


class ScreenElement(Model):
    kind: ScreenElementKind
    label: str | None = Field(default=None, description="Short label, if any: literal text "
                                                        "the screen displays.")
    content: str | None = Field(default=None, description="Text or value shown, if any: "
                                                          "literal text the screen displays.")
    note: str | None = Field(default=None, description="Author note about this element (why "
                             "it matters, which one it is). Never drawn and never sent to the "
                             "image model.")
    emphasis: bool = False
    tone: Tone = Field(default=Tone.NEUTRAL,
                       description="Semantic color; consecutive buttons render side by side.")

    @model_validator(mode="before")
    @classmethod
    def _split_notes(cls, data):
        """A note written inside `content` or `label` moves to `note` (Phase 4): only
        on-screen words reach the renderer, the prompt and the screen-text check."""
        if not isinstance(data, dict):
            return data
        notes = [data["note"]] if data.get("note") else []
        out = dict(data)
        for key in ("content", "label"):
            v = out.get(key)
            m = _NOTE.match(v) if isinstance(v, str) else None
            if m:
                out[key] = m.group("text")
                notes.append(m.group("note").strip())
        if notes:
            out["note"] = "; ".join(notes)
        return out


class Screen(Model):
    """A UI state of the subject product, drawn abstractly in the comic's style.

    Per Cheng: show only what the reader needs to understand the moment.
    """

    id: Slug
    device: str = Field(description="Where it's shown, e.g. 'watch face', 'phone', 'kiosk'.")
    purpose: str = Field(description="What this screen communicates in the story (an author "
                                     "note: never drawn, never sent to the image model).")
    title: str | None = Field(default=None, description="The words in the screen's title bar "
                              "(app or page name), if it shows one.")
    elements: list[ScreenElement] = Field(default_factory=list)
    reference_image: str | None = Field(
        default=None, description="Optional author-supplied image of this screen (project-"
        "relative path). When given, it is copied onto the device exactly (D4), never redrawn.")

    @property
    def primary_action(self) -> ScreenElement | None:
        """The screen's main button: the accent one, else the only one."""
        buttons = [e for e in self.elements if e.kind == ScreenElementKind.BUTTON]
        accent = [e for e in buttons if e.tone == Tone.ACCENT]
        return accent[0] if accent else (buttons[0] if len(buttons) == 1 else None)


class FeatureRule(Model):
    id: Slug
    description: str = Field(description="Plain-language rule, e.g. when the alert fires.")
    formal: str | None = Field(
        default=None,
        description="Optional precise statement (pseudo-code or math) of the rule.",
    )


class Feature(Model):
    id: Slug
    name: str
    description: str
    rules: list[FeatureRule] = Field(default_factory=list)
    screens: list[Slug] = Field(default_factory=list, description="Screen ids this feature uses.")
    depicted_as: str | None = Field(
        default=None,
        description="How the comic should make this feature legible to readers.",
    )


class SubjectProduct(Artifact):
    KIND = "product"

    name: str
    tagline: str | None = None
    form_factor: str = Field(description="E.g. 'wearable watch app', 'web dashboard'.")
    summary: str
    features: list[Feature] = Field(default_factory=list)
    screens: list[Screen] = Field(default_factory=list)
    incidental: list[str] = Field(
        default_factory=list,
        description=(
            "Product behaviors that matter to the story but aren't the featured "
            "capability (e.g. 'shows ad notifications')."
        ),
    )
