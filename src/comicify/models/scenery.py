"""Sets (locations) and props (objects, including subject-product devices)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .base import Artifact, Model, Slug


class Furniture(Model):
    """Something in the set a character sits on, leans against or works at (Phase 6)."""

    name: str = Field(description="How the illustrator should see it, e.g. 'the big shady "
                                  "oak beside the path', 'the reception counter'.")
    kind: Literal["bench", "chair", "stool", "sofa", "log", "stump", "rock", "ledge", "wall",
                  "tree", "post", "desk", "counter", "vehicle"]
    size: list[float] | None = Field(
        default=None, min_length=3, max_length=3,
        description="Width, height, depth in metres, if not the kind's usual size.")


class Set(Artifact):
    KIND = "set"

    id: Slug
    name: str
    description: str = Field(description="What the backdrop shows, for the illustrator.")
    time_of_day: str | None = None
    mood: str = Field(description="Light, weather, and feeling, in plain words.")
    horizon: float = Field(
        default=0.6, ge=0, le=1, description="Horizon height as a fraction from the top."
    )
    landmarks: list[str] = Field(
        default_factory=list,
        description="Recognizable features used for continuity, e.g. 'the big oak at the finish'.",
    )
    furniture: list[Furniture] = Field(
        default_factory=list,
        description="Optional: what characters sit on, lean against or work at here (a desk, "
                    "a counter, a bench, a car, the napping tree), for 3D blocking. Empty: "
                    "read from the landmarks.")


class Prop(Model):
    id: Slug
    name: str
    description: str
    product_device: bool = Field(
        default=False, description="True if this prop *is* the subject product (shows screens)."
    )
    device: str | None = Field(
        default=None, description="Device form factor if product_device, e.g. 'watch', 'phone'."
    )
    screens: list[Slug] = Field(default_factory=list, description="Screen ids it can display.")


class Props(Artifact):
    KIND = "props"

    props: list[Prop]
