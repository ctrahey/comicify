"""The image/video model table (`models.yaml`): endpoints and per-output prices by name."""

from __future__ import annotations

from enum import StrEnum
from functools import cache
from pathlib import Path

from pydantic import BaseModel, Field

from .. import yamlio

MODELS_FILE = Path(__file__).parent / "models.yaml"


class MediaKind(StrEnum):
    IMAGE = "image"
    VIDEO = "video"


class ModelSpec(BaseModel):
    name: str = ""
    provider: str = "fal"
    endpoint: str
    kind: MediaKind = MediaKind.IMAGE
    price_usd: float = Field(description="Estimated price per output.")
    image_field: str | None = None
    max_images: int = 0
    output_key: str = "images"
    ext: str = Field(default=".png", description="File type the pipeline stores outputs as.")

    @property
    def model_ref(self) -> str:
        """The usage ledger's `provider:endpoint` name for this model."""
        return f"{self.provider}:{self.endpoint}"

    @property
    def takes_list(self) -> bool:
        return bool(self.image_field and self.image_field.endswith("_urls"))

    def estimate(self, outputs: int) -> float:
        return round(self.price_usd * outputs, 6)


class Catalog(BaseModel):
    models: dict[str, ModelSpec]

    def get(self, name: str) -> ModelSpec:
        try:
            return self.models[name]
        except KeyError:
            raise KeyError(f"unknown image model {name!r}; known: "
                           f"{', '.join(sorted(self.models))}") from None


@cache
def load_catalog(path: Path = MODELS_FILE) -> Catalog:
    data = yamlio.loads(path.read_text(encoding="utf-8")) or {}
    cat = Catalog.model_validate(data)
    for name, spec in cat.models.items():
        spec.name = name
    return cat


def model_spec(name: str) -> ModelSpec:
    return load_catalog().get(name)
