"""One real, paid fal call to verify D6 (data-URI inputs) and the request cache.

Not run by pytest. Costs one call to the cheapest edit model in the table
(flux-klein-edit, ~$0.009). Usage:

    uv run python scripts/imaging_smoke.py [PROJECT_DIR]

PROJECT_DIR defaults to a fresh temporary directory; a prompt.md is created if
missing. The run sends a small generated PNG inline as a data URI, then repeats
the same request and asserts it is served from the cache with zero provider calls.
The fal key is read via the user config's env_files and never printed.
"""

from __future__ import annotations

import struct
import sys
import tempfile
import zlib
from pathlib import Path

from comicify.imaging import FalImageModel, Imaging, InputImage, InputMode
from comicify.project import Project
from comicify.usage import spend

MODEL = "flux-klein-edit"
ARGS = {
    "prompt": "Repaint image 1 as a flat-color comic illustration: a red box on a gray floor, "
              "bold ink outlines, no text.",
    "image_size": "square",
    "num_images": 1,
    "seed": 1,
    "enable_prompt_expansion": False,
    "output_format": "png",
}


def tiny_png(size: int = 256) -> bytes:
    """A small RGB PNG (gray floor, red box), encoded without extra dependencies."""
    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            inside = size // 4 <= x < 3 * size // 4 and size // 3 <= y < 5 * size // 6
            row += bytes((200, 40, 40) if inside else (150, 150, 150) if y > size // 2
                         else (235, 235, 235))
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(
            ">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")


class Counting:
    def __init__(self, inner):
        self.inner, self.provider, self.calls = inner, inner.provider, 0

    def run(self, spec, args, images):
        self.calls += 1
        return self.inner.run(spec, args, images)


def main() -> None:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="comicify-smoke-"))
    root.mkdir(parents=True, exist_ok=True)
    if not (root / "prompt.md").exists():
        (root / "prompt.md").write_text("# imaging smoke test\n", encoding="utf-8")
    project = Project.locate(root)
    project.ensure_layout()

    model = Counting(FalImageModel(input_mode=InputMode.DATA_URI))
    imaging = Imaging(project, model)
    image = InputImage(tiny_png())
    out = project.assets_dir / "smoke" / "box"
    print(f"project: {root}\ninput: {len(image.data)} bytes as a data URI")

    first = imaging.generate(MODEL, ARGS, [image], out=out, stage="smoke")
    print(f"call 1: cached={first.cached} request={first.provenance.request_id} "
          f"seed={first.provenance.seed} est=${first.provenance.est_cost_usd} "
          f"files={[str(f) for f in first.files]}")
    second = imaging.generate(MODEL, ARGS, [image], out=out, stage="smoke")
    print(f"call 2: cached={second.cached} provider calls so far={model.calls}")
    assert second.cached and model.calls == 1, "expected a cache hit with zero new calls"
    assert [f.read_bytes() for f in first.files] == [f.read_bytes() for f in second.files]
    print(spend(project).line())


if __name__ == "__main__":
    main()
