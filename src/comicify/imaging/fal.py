"""fal.ai implementation of `ImageModel`: queue submit → result → download.

Input images (D6) go inline as data URIs by default, so product screens and
character sheets never sit in fal's public storage. `InputMode.UPLOAD` is the
fallback for endpoints that reject data URIs or inputs too large to inline: it
uploads to the fal CDN (public URLs) once per image per process.

The API key comes from `FAL_KEY`, which the user config exports from a file:

    [env_files]
    FAL_KEY = "~/.config/comicify/fal-key"

It is passed to the client only; never logged, printed, or put in a URL.
"""

from __future__ import annotations

import base64
import os
from collections.abc import Callable, Sequence
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any

from .base import InputImage, Media, ProviderResult
from .catalog import ModelSpec

DOWNLOAD_TIMEOUT_S = 120


class ImagingConfigError(Exception):
    pass


class InputMode(StrEnum):
    DATA_URI = "data-uri"  # default: inputs travel inside the request, nothing is stored
    UPLOAD = "upload"  # fal CDN upload; the URL is public


def fal_key() -> str:
    from ..llm import load_user_config
    load_user_config()
    key = os.environ.get("FAL_KEY", "").strip()
    if not key:
        raise ImagingConfigError(
            "FAL_KEY is not set. Put the key in a file and reference it from "
            "~/.config/comicify/config.toml:\n\n  [env_files]\n  FAL_KEY = \"~/.config/comicify/fal-key\"")
    return key


def _http_get(url: str) -> tuple[bytes, str | None]:
    import httpx
    r = httpx.get(url, timeout=DOWNLOAD_TIMEOUT_S, follow_redirects=True)
    r.raise_for_status()
    return r.content, r.headers.get("content-type")


def _decode_data_uri(uri: str) -> tuple[bytes, str]:
    head, _, payload = uri.partition(",")
    media_type = head.removeprefix("data:").split(";")[0] or "application/octet-stream"
    return base64.b64decode(payload), media_type


_BY_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
           ".webp": "image/webp", ".mp4": "video/mp4"}


class FalImageModel:
    """Runs requests through fal's queue. `client` (a `fal_client.SyncClient`-like
    object with `submit` and `upload`) and `fetch` are injectable for tests."""

    provider = "fal"

    def __init__(self, *, input_mode: InputMode | str = InputMode.DATA_URI,
                 client: Any = None, fetch: Callable[[str], tuple[bytes, str | None]] | None = None):
        self.input_mode = InputMode(input_mode)
        self._client = client
        self._fetch = fetch or _http_get
        self._uploads: dict[str, str] = {}  # input digest → CDN URL (upload mode)

    @property
    def client(self) -> Any:
        if self._client is None:
            import fal_client
            self._client = fal_client.SyncClient(key=fal_key())
        return self._client

    def run(self, spec: ModelSpec, args: dict[str, Any],
            images: Sequence[InputImage]) -> ProviderResult:
        arguments = dict(args)
        if images:
            if not spec.image_field:
                raise ValueError(f"{spec.name} takes no input images")
            if len(images) > spec.max_images:
                raise ValueError(f"{spec.name} takes at most {spec.max_images} images, "
                                 f"got {len(images)}")
            refs = [self._ref(img) for img in images]
            arguments[spec.image_field] = refs if spec.takes_list else refs[0]

        handle = self.client.submit(spec.endpoint, arguments=arguments)
        data = handle.get()
        media = data.get(spec.output_key)
        if media is None and spec.output_key.endswith("s"):
            single = data.get(spec.output_key[:-1])
            media = [single] if single else []
        if isinstance(media, dict):
            media = [media]
        outputs = [self._download(m) for m in media or []]
        if not outputs:
            raise RuntimeError(f"{spec.endpoint} returned no {spec.output_key} "
                               f"(request {handle.request_id})")
        meta = {k: v for k, v in data.items() if k not in (spec.output_key, spec.output_key[:-1])}
        seed = data.get("seed")
        return ProviderResult(outputs, handle.request_id,
                              seed if isinstance(seed, int) else None, meta)

    def _ref(self, img: InputImage) -> str:
        if self.input_mode is InputMode.DATA_URI:
            return "data:{};base64,{}".format(img.media_type, base64.b64encode(img.data).decode())
        if img.digest not in self._uploads:
            self._uploads[img.digest] = self.client.upload(img.data, img.media_type)
        return self._uploads[img.digest]

    def _download(self, m: dict[str, Any]) -> Media:
        url = m["url"]
        if url.startswith("data:"):
            data, media_type = _decode_data_uri(url)
            return Media(data, m.get("content_type") or media_type)
        data, header_type = self._fetch(url)
        ext = PurePosixPath(url.split("?")[0]).suffix.lower()
        media_type = (m.get("content_type") or (header_type or "").split(";")[0]
                      or _BY_EXT.get(ext) or "image/png")
        return Media(data, media_type)
