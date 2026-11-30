"""Image generation with a content-addressed cache, provenance and usage accounting.

    Imaging(project).generate("seedream-5-flash-edit", {"prompt": ...},
                              [clay_png, sheet_png], out=assets / "p01", stage="panel-render")

- **Cache** (`.comicify/cache/images/<key>/`, gitignored): the key is a digest of
  provider + endpoint + canonical args + the input images' content digests, in
  order. Paths and upload URLs never enter the key, so a moved file still hits and
  a re-encoded or edited image always misses. A hit makes zero provider calls and
  rewrites the same bytes and the same sidecar, so re-renders are byte-identical.
- **Provenance**: each output gets `<name>.provenance.yaml` beside it: model,
  endpoint, args, request id, seed, input digests, estimated cost, timestamp.
- **Usage**: every call (hits included, flagged `cached`) goes to
  `.comicify/usage.jsonl`; the returned `usage` is what a stage passes to
  `Manifest.record`, so the manifest carries image cost next to token usage.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .. import budget, yamlio
from ..project import Project
from ..usage import Usage, record
from .base import ImageModel, InputImage, Media
from .catalog import Catalog, MediaKind, ModelSpec, load_catalog

CACHE_SUBDIR = "images"
RECORD_FILE = "record.json"
SIDECAR_SUFFIX = ".provenance.yaml"


class Provenance(BaseModel):
    model: str  # name in the model table
    provider: str
    endpoint: str
    args: dict[str, Any]  # without the input images (those are `inputs`)
    inputs: list[str]  # content digests of the input images, in order
    request_id: str | None = None
    seed: int | None = None
    est_cost_usd: float
    outputs: int
    created_at: str
    duration_s: float
    cache_key: str
    # per-output fields (set on each sidecar)
    index: int | None = None
    output_digest: str | None = None


@dataclass(frozen=True)
class ImageResult:
    files: list[Path]
    provenance: Provenance
    usage: Usage  # the call's cost (the original cost, for cache hits)
    cached: bool
    model: str  # usage-ledger name, `fal:<endpoint>`; pass to Manifest.record


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def cache_key(spec: ModelSpec, args: dict[str, Any], images: Sequence[InputImage],
              salt: str | None = None) -> str:
    payload = {"provider": spec.provider, "endpoint": spec.endpoint, "args": args,
               "inputs": [img.digest for img in images]}
    if salt:
        payload["salt"] = salt
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def sidecar_path(output: Path) -> Path:
    return output.with_name(output.stem + SIDECAR_SUFFIX)


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _output_paths(out: Path, outputs: list[Media]) -> list[Path]:
    if len(outputs) == 1:
        return [out.with_suffix(outputs[0].ext)]
    return [out.with_name(f"{out.stem}-{i + 1}{m.ext}") for i, m in enumerate(outputs)]


class Imaging:
    def __init__(self, project: Project, model: ImageModel | None = None, *,
                 catalog: Catalog | None = None, use_cache: bool = True):
        self.project = project
        self._model = model
        self.catalog = catalog or load_catalog()
        self.use_cache = use_cache

    @property
    def model(self) -> ImageModel:
        if self._model is None:
            from .fal import FalImageModel
            self._model = FalImageModel()
        return self._model

    @property
    def cache_dir(self) -> Path:
        return self.project.cache_dir / CACHE_SUBDIR

    def generate(self, model: str, args: dict[str, Any],
                 images: Sequence[InputImage | Path | str] = (), *, out: Path,
                 stage: str, salt: str | None = None) -> ImageResult:
        """Run (or replay) one request and write its outputs at `out` (the suffix
        comes from the media type; several outputs become `out-1`, `out-2`, …).
        `salt` enters the cache key but is never sent: a retry of the same request
        (a second render attempt) is a new sample, and replays as itself."""
        spec = self.catalog.get(model)
        inputs = [i if isinstance(i, InputImage) else InputImage.from_path(i) for i in images]
        if spec.image_field and spec.image_field in args:
            raise ValueError(f"pass input images via `images`, not args[{spec.image_field!r}]")
        args = json.loads(canonical_json(args))  # JSON-only, canonical, detached copy
        key = cache_key(spec, args, inputs, salt)
        entry = self.cache_dir / key

        if self.use_cache and (hit := self._load(entry)) is not None:
            prov, media = hit
            cached = True
        else:
            estimate = spec.estimate(int(args.get("num_images", 1) or 1))
            budget.reserve(estimate, f"{stage} ({spec.name})")
            try:
                prov, media = self._call(spec, args, inputs, key)
            finally:
                budget.release(estimate)
            self._store(entry, prov, media)
            cached = False

        files = _output_paths(out, media)
        out.parent.mkdir(parents=True, exist_ok=True)
        for i, (f, m) in enumerate(zip(files, media)):
            if not (f.exists() and f.read_bytes() == m.data):
                f.write_bytes(m.data)
            side = prov.model_copy(update={"index": i, "output_digest": _digest(m.data)})
            text = yamlio.dumps(side, exact=True)
            sp = sidecar_path(f)
            if not (sp.exists() and sp.read_text(encoding="utf-8") == text):
                sp.write_text(text, encoding="utf-8")

        usage = self._usage(spec, prov)
        record(self.project, stage, spec.model_ref, usage, cached=cached,
               request_id=prov.request_id)
        return ImageResult(files, prov, usage, cached, spec.model_ref)

    # --- internals ---------------------------------------------------------------
    def _call(self, spec: ModelSpec, args: dict[str, Any], inputs: list[InputImage],
              key: str) -> tuple[Provenance, list[Media]]:
        started = time.monotonic()
        result = self.model.run(spec, args, inputs)
        seed = result.seed if result.seed is not None else args.get("seed")
        prov = Provenance(
            model=spec.name, provider=spec.provider, endpoint=spec.endpoint, args=args,
            inputs=[i.digest for i in inputs], request_id=result.request_id,
            seed=seed if isinstance(seed, int) else None,
            est_cost_usd=spec.estimate(len(result.outputs)), outputs=len(result.outputs),
            created_at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            duration_s=round(time.monotonic() - started, 2), cache_key=key,
        )
        return prov, result.outputs

    @staticmethod
    def _usage(spec: ModelSpec, prov: Provenance) -> Usage:
        n = prov.outputs
        return Usage(requests=1, duration_s=prov.duration_s, est_cost_usd=prov.est_cost_usd,
                     images=n if spec.kind is MediaKind.IMAGE else None,
                     videos=n if spec.kind is MediaKind.VIDEO else None)

    @staticmethod
    def _load(entry: Path) -> tuple[Provenance, list[Media]] | None:
        rec_path = entry / RECORD_FILE
        if not rec_path.exists():
            return None
        rec = json.loads(rec_path.read_text(encoding="utf-8"))
        media = []
        for f in rec["files"]:
            p = entry / f["name"]
            if not p.exists():
                return None
            data = p.read_bytes()
            if _digest(data) != f["digest"]:
                return None  # damaged entry: treat as a miss
            media.append(Media(data, f["media_type"]))
        return Provenance.model_validate(rec["provenance"]), media

    @staticmethod
    def _store(entry: Path, prov: Provenance, media: list[Media]) -> None:
        tmp = entry.with_name(f".{entry.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        files = []
        for i, m in enumerate(media):
            name = f"out-{i}{m.ext}"
            (tmp / name).write_bytes(m.data)
            files.append({"name": name, "media_type": m.media_type, "digest": _digest(m.data)})
        (tmp / RECORD_FILE).write_text(json.dumps(
            {"files": files, "provenance": prov.model_dump(mode="json")}, indent=1),
            encoding="utf-8")
        if entry.exists():
            shutil.rmtree(entry)
        try:
            tmp.rename(entry)
        except OSError:  # another worker stored the same key first
            shutil.rmtree(tmp, ignore_errors=True)
