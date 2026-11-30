"""The provider-facing contract: one paid image/video call, no caching or accounting.

An `ImageModel` runs exactly one request against a model from the table and
returns the media bytes. Everything around that (the content-addressed cache,
provenance sidecars, the usage ledger) lives in `imaging.service`, so a provider
implementation stays a thin transport and tests can swap in a fake.
"""

from __future__ import annotations

import hashlib
import mimetypes
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .catalog import ModelSpec

_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "video/mp4": ".mp4"}


@dataclass(frozen=True)
class InputImage:
    """An input image as bytes; its identity is its content, never its path or URL."""
    data: bytes = field(repr=False)
    media_type: str = "image/png"

    @classmethod
    def from_path(cls, path: Path | str) -> InputImage:
        p = Path(path)
        media_type = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        return cls(p.read_bytes(), media_type)

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.data).hexdigest()


@dataclass(frozen=True)
class Media:
    """One output file."""
    data: bytes = field(repr=False)
    media_type: str = "image/png"

    @property
    def ext(self) -> str:
        return _EXT.get(self.media_type) or mimetypes.guess_extension(self.media_type) or ".bin"


@dataclass(frozen=True)
class ProviderResult:
    outputs: list[Media]
    request_id: str | None = None
    seed: int | None = None
    response: dict[str, Any] = field(default_factory=dict)  # metadata minus the media


@runtime_checkable
class ImageModel(Protocol):
    """A provider that can run one request for a model in the table."""

    provider: str

    def run(self, spec: ModelSpec, args: dict[str, Any],
            images: Sequence[InputImage]) -> ProviderResult:
        """Submit `args` plus `images` (in order, into `spec.image_field`) and wait
        for the result. Never cached; every call is billed."""
        ...
