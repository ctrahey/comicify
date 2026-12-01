"""Generative look stages (art pack `method: generative`): sheets, compiled requests, panels.

    character-sheet → assets/<look>/characters/<id>/sheet.png       text-to-image, frozen
    panel-request   → assets/<look>/panels/<panel>.request.yaml     code: compiled prompt + inputs
    panel-style-ref → assets/<look>/panels/<panel>.style.png        code: a character-less
                                                                    panel's style reference
    panel-render    → assets/<look>/panels/<panel>.check.yaml       render from the lettered
                      (+ panels/takes/<panel>-<n>[-raw].jpg)        layout, remove its lettering,
                                                                    register, vision, letters,
                                                                    retry ≤3, pass or flag
    panel-art-crop  → assets/<look>/panels/<panel>.jpg               the chosen take, registered

Panels that draw no character and frame an object (an insert, an extreme close-up, a
product screen) have no character sheet to carry the look, so they render in a second
pass: after the other panels, each gets a crop of the nearest painted panel of its set,
clear of faces, as a style-only image (`panel-style-ref`).

Every paid call goes through `Imaging.generate` (cache, provenance sidecar, usage
ledger) or `LLM.vision` (cached by image content). The request file and the lettered
layout are the panel render's only non-image inputs, so a shot list edit that doesn't
change a panel's prompt or letters leaves it fresh, and an unchanged re-render makes no
provider calls at all.
"""

from __future__ import annotations

import io
from pathlib import Path

from pydantic import Field

from .. import yamlio
from ..compiler import (
    PANEL_TEMPLATE, SHEET_TEMPLATE, panel_prompt, request_digest_inputs, sheet_prompt,
    template_digest,
)
from ..imaging import model_spec, sidecar_path
from ..models import (
    ArtPack, Cast, Character, Composition, Dialogue, Props, Set, ShotList, SubjectProduct,
)
from ..product_ui import SCREEN_VERSION, screen_plan, screens_by_id
from ..models.base import Model
from .blocking import blocking_panels, composition, load_blocking, load_layout
from .core import Context, Job, Output

SHEET_VERSION = 1
REQUEST_VERSION = 6
RENDER_VERSION = 2
STYLE_VERSION = 1
CROP_VERSION = 1
PANEL_WIDTH = 1280  # requested; the model picks a nearby size of the same aspect
PANEL_MAX_SIDE = 1600
STYLE_MAX_SIDE = 768  # a style reference's longer side, px
STYLE_MIN_SHARE = 0.2  # a crop clear of faces must keep this share of its panel
FACE_PAD = 0.35  # faces are avoided with this much of their size around them


class PanelRequest(Model):
    """Exactly what the panel render sends (minus image bytes): reviewable before paying."""

    panel: str
    model: str
    args: dict
    images: list[str] = Field(description="Project-relative input images, in order: clay, "
                              "sheets, then a character-less panel's style reference.")
    notes: list[str] = Field(default_factory=list)
    screen: "RequestScreen | None" = Field(default=None, description="The panel's product "
                                           "screen and how it is drawn (Phase 4).")


class RequestScreen(Model):
    prop: str
    screen: str
    mode: str = Field(description="'composite': code fills the drawn screen (inserts, "
                                  "reference images); 'drawn': the model draws its words.")
    legible: bool
    glass: list[float] | None = Field(default=None, description="Composite inserts: where "
                                      "image 1 puts the key-color screen, panel-normalized.")
    reference_image: str | None = None


PanelRequest.model_rebuild()


def _panel(ctx: Context, pid: str):
    return next(p for p in ctx.store.shotlist().panels if p.id == pid)


def sheet_characters(ctx: Context) -> list[str]:
    """Characters in this look's painted panels (only the proofed ones, for a proof)."""
    pids = set(blocking_panels(ctx))
    seen: dict[str, None] = {}
    for p in ctx.store.shotlist().panels:
        if p.id in pids:
            for c in p.characters:
                seen[c.character] = None
    return [c for c in ctx.store.character_ids() if c in seen]


def _groups(ctx: Context) -> set[str]:
    return {m.id for m in ctx.store.cast().members if m.is_group}


def _store_as(files: list[Path], want: Path) -> bytes:
    """The generated file's bytes in the asset's format (converted if the model returned
    another format; the sidecar moves with it)."""
    got = files[0]
    data = got.read_bytes()
    if got.suffix.lower() == want.suffix.lower():
        return data
    from PIL import Image
    buf = io.BytesIO()
    fmt = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}[want.suffix.lower()]
    Image.open(io.BytesIO(data)).convert("RGB").save(buf, format=fmt, quality=95)
    side = sidecar_path(got)
    if side.exists():
        side.replace(sidecar_path(want))
    got.unlink()
    return buf.getvalue()


# --- style references for character-less panels ---------------------------------------------


def styled_panels(ctx: Context) -> set[str]:
    """Panels with no character sheet that frame an object: an insert or extreme close-up, or
    a product screen. Nothing carries the look into them (a flat card on a plain wash), so
    they take a style reference and render after the others."""
    from ..compiler import OBJECT_SHOTS
    from ..models.shotlist import Shot
    st = ctx.store
    out = set()
    for p in st.shotlist().panels:
        if any(st.path(Character, c.character).exists() for c in p.characters):
            continue
        if Shot(p.shot) in OBJECT_SHOTS or any(pp.screen for pp in p.props):
            out.add(p.id)
    return out


def _all_painted(ctx: Context) -> list[str]:
    import dataclasses
    return blocking_panels(dataclasses.replace(ctx, only=None))


def style_candidates(ctx: Context, pid: str) -> list[str]:
    """Painted panels of the same set that render in the first pass, nearest first in reading
    order (the earlier one on a tie): deterministic from the shot list alone."""
    panels = ctx.store.shotlist().panels
    order = {p.id: i for i, p in enumerate(panels)}
    me = next(p for p in panels if p.id == pid)
    styled = styled_panels(ctx)
    pool = [q for q in _all_painted(ctx) if q not in styled and q != pid
            and next(p for p in panels if p.id == q).set == me.set]
    return sorted(pool, key=lambda q: (abs(order[q] - order[pid]), order[q]))


def clear_of_faces(faces: list[list[float]], w: float, h: float
                   ) -> tuple[float, float, float, float]:
    """The largest band of a w×h panel clear of every face (padded): left of, right of,
    above or below them all; the whole panel when there are none. Normalized 0–1."""
    if not faces:
        return 0.0, 0.0, 1.0, 1.0
    x0 = min(f[0] - FACE_PAD * (f[2] - f[0]) for f in faces) / w
    y0 = min(f[1] - FACE_PAD * (f[3] - f[1]) for f in faces) / h
    x1 = max(f[2] + FACE_PAD * (f[2] - f[0]) for f in faces) / w
    y1 = max(f[3] + FACE_PAD * (f[3] - f[1]) for f in faces) / h
    bands = [(0.0, 0.0, max(0.0, x0), 1.0), (min(1.0, x1), 0.0, 1.0, 1.0),
             (0.0, 0.0, 1.0, max(0.0, y0)), (0.0, min(1.0, y1), 1.0, 1.0)]
    return max(bands, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))


def style_source(ctx: Context, pid: str):
    """(panel, its check, the crop box) for a styled panel's reference: the nearest
    candidate already painted whose art leaves a large enough band clear of faces."""
    from ..models.lettering import PanelCheck
    for q in style_candidates(ctx, pid):
        path = ctx.store.panel_check_path(q)
        if not path.exists():
            continue
        chk = yamlio.read_model(path, PanelCheck)
        a = chk.take(chk.chosen)
        faces = [list(b) for b in (a.faces.values() if a else [])]
        box = clear_of_faces(faces, chk.width, chk.height)
        if (box[2] - box[0]) * (box[3] - box[1]) >= STYLE_MIN_SHARE:
            return q, chk, box
    return None


def style_crop(art, window, box) -> bytes:
    """The reference's pixels: the chosen art's registered window, cropped to `box` (0–1),
    no larger than STYLE_MAX_SIDE; PNG bytes (deterministic)."""
    from PIL import Image
    x0, y0, x1, y1 = window
    w, h = x1 - x0, y1 - y0
    c = (round(x0 + box[0] * w), round(y0 + box[1] * h), round(x0 + box[2] * w),
         round(y0 + box[3] * h))
    im = art.convert("RGB").crop(c)
    k = min(1.0, STYLE_MAX_SIDE / max(im.size))
    if k < 1:
        im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))),
                       Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


class StyleRefStage:
    """A styled panel's reference, cut from its source's chosen art: the bytes feed the
    request, so a new take of the source re-renders the panel that borrows its look."""

    name = "panel-style-ref"

    def jobs(self, ctx: Context) -> list[Job]:
        from PIL import Image
        st = ctx.store
        jobs = []
        for pid in blocking_panels(ctx):
            if pid not in styled_panels(ctx):
                continue
            found = style_source(ctx, pid)
            if found is None:
                continue
            q, chk, box = found
            art = ctx.project.root / chk.art

            def produce(art=art, chk=chk, box=box) -> Output:
                return Output(style_crop(Image.open(art), chk.window, box))
            jobs.append(Job(stage=self.name, key=f"{self.name}:{pid}",
                            output=st.panel_style_path(pid),
                            produced_by=f"{self.name}@code-v{STYLE_VERSION}",
                            inputs=[st.panel_check_path(q), art], produce=produce))
        return jobs


def _pass(ctx: Context, part: str | None) -> list[str]:
    """This pass's panels: "cast" (everything a sheet or a set carries), "styled" (the
    character-less object panels, after them), or None for all."""
    pids = blocking_panels(ctx)
    if part is None:
        return pids
    styled = styled_panels(ctx)
    return [p for p in pids if (p in styled) == (part == "styled")]


# --- character sheets ---------------------------------------------------------------------


class CharacterSheetStage:
    name = "character-sheet"

    def jobs(self, ctx: Context) -> list[Job]:
        st = ctx.store
        art = st.art()
        groups = _groups(ctx)
        version = f"character-sheet@v{SHEET_VERSION}:{template_digest(SHEET_TEMPLATE)}"

        def produce(cid: str) -> Output:
            compiled = sheet_prompt(st.character(cid), art, group=cid in groups)
            args = {"prompt": compiled.prompt, "image_size": "landscape_16_9",
                    "seed": art.generative.seed, "enable_prompt_expansion": False,
                    "output_format": "png"}
            out = st.character_sheet_path(cid)
            res = ctx.require_imaging().generate(art.generative.sheet_model, args, [],
                                                 out=out.with_suffix(""), stage=self.name)
            return Output(_store_as(res.files, out), res.model, res.usage)

        return [Job(stage=self.name, key=f"{self.name}:{cid}",
                    output=st.character_sheet_path(cid), produced_by=version,
                    inputs=[st.path(Character, cid), st.path(ArtPack), st.path(Cast)],
                    produce=lambda cid=cid: produce(cid))
                for cid in sheet_characters(ctx)]


# --- panel requests (code) ----------------------------------------------------------------


def panel_size(aspect: float) -> dict[str, int]:
    w, h = PANEL_WIDTH, round(PANEL_WIDTH / aspect / 16) * 16
    if h > PANEL_MAX_SIDE:
        w, h = round(PANEL_MAX_SIDE * aspect / 16) * 16, PANEL_MAX_SIDE
    return {"width": w, "height": max(h, 256)}


def compile_request(ctx: Context, pid: str, comp: Composition | None = None) -> PanelRequest:
    st = ctx.store
    art = st.art()
    panel = _panel(ctx, pid)
    spec = model_spec(art.generative.panel_model)
    blocking = load_blocking(ctx, pid)
    comp = (comp or composition(ctx)).for_panel(pid)
    chars = {c.character: st.character(c.character) for c in panel.characters
             if st.path(Character, c.character).exists()}
    notes = list(blocking.notes)
    layout_path = st.blocking_dir(pid) / "layout.yaml"
    lettered = layout_path.exists() and load_layout(ctx, pid).has_lettering
    # Image 1 is the lettered layout (or the clay, for a panel with no lettering); every
    # character showing any part of themselves gets a sheet.
    cast = list(chars)
    room = max(0, spec.max_images - 1)
    if len(cast) > room:
        notes.append(f"{len(cast)} characters but {spec.name} takes {spec.max_images} images; "
                     f"sheets dropped for {', '.join(cast[room:])}")
        cast = cast[:room]
    ref_index = {cid: i + 2 for i, cid in enumerate(cast)}
    props = {p.id: p for p in st.props().props}
    screens = any(pp.screen for pp in panel.props)
    screen, rscreen = None, None
    if screens and st.path(SubjectProduct).exists():
        product = st.product()
        plan = screen_plan(panel, product, st.props())
        if plan is not None:
            sc = screens_by_id(product)[plan.screen]
            screen = (sc, plan)
            rscreen = RequestScreen(prop=plan.prop, screen=plan.screen, mode=plan.mode,
                                    legible=plan.legible,
                                    glass=blocking.device.glass if blocking.device else None,
                                    reference_image=sc.reference_image)
    style = st.panel_style_path(pid)
    styled = not cast and pid in styled_panels(ctx) and style.exists()
    if styled:
        notes.append("style reference: " + ctx.project.rel(style))
    compiled = panel_prompt(
        panel, characters={c: chars[c] for c in cast}, art=art,
        style_ref=len(cast) + 2 if styled else None,
        set_=st.set(panel.set) if st.path(Set, panel.set).exists() else None, props=props,
        comp=comp, groups=_groups(ctx), ref_index=ref_index,
        placeholders=[(b.role, b.name) if b.name else b.role for b in blocking.boxes], screens=screens, lettered=lettered,
        screen=screen, device_box=blocking.device.body if blocking.device else None)
    first = st.blocking_dir(pid) / ("lettered.png" if lettered else "clay.png")
    images = [first, *(st.character_sheet_path(c) for c in cast),
              *([style] if styled else [])]
    args = {"prompt": compiled.prompt, "image_size": panel_size(blocking.aspect),
            "num_images": 1}
    return PanelRequest(panel=pid, model=spec.name, args=args,
                        images=[ctx.project.rel(p) for p in images], notes=notes,
                        screen=rscreen)


class PanelRequestStage:
    name = "panel-request"

    def __init__(self, part: str | None = None):
        self.part = part

    def jobs(self, ctx: Context) -> list[Job]:
        st = ctx.store
        version = (f"panel-request@v{REQUEST_VERSION}:{template_digest(PANEL_TEMPLATE)}"
                   f"+{request_digest_inputs()}")
        cache: dict[str, Composition] = {}

        def produce(pid: str) -> Output:
            comp = cache.setdefault("c", composition(ctx))
            return Output(compile_request(ctx, pid, comp))

        jobs = []
        styled = styled_panels(ctx)
        for pid in _pass(ctx, self.part):
            panel = _panel(ctx, pid)
            inputs = [st.path(ShotList), st.path(ArtPack), st.path(Props), st.path(Cast),
                      st.blocking_dir(pid) / "figures.yaml", st.blocking_dir(pid) / "layout.yaml",
                      *(st.path(Character, c.character) for c in panel.characters)]
            if st.path(Set, panel.set).exists():
                inputs.append(st.path(Set, panel.set))
            if st.path(Composition).exists():
                inputs.append(st.path(Composition))
            if any(pp.screen for pp in panel.props) and st.path(SubjectProduct).exists():
                inputs.append(st.path(SubjectProduct))  # the screen's words (Phase 4)
            if pid in styled:
                inputs.append(st.panel_style_path(pid))
            jobs.append(Job(stage=self.name, key=f"{self.name}:{pid}",
                            output=st.panel_request_path(pid), produced_by=version,
                            inputs=inputs, produce=lambda pid=pid: produce(pid)))
        return jobs


# --- panel renders (paid): render → remove → register → vision → letters → check --------


def panel_art_ext(art: ArtPack) -> str:
    return model_spec(art.generative.panel_model).ext


class PanelRenderStage:
    """One job per panel, writing `<panel>.check.yaml`: up to MAX_ATTEMPTS renders in sequence
    (each verified before the next is paid for), then pass, or flag with a note. Every take is
    kept under `panels/takes/` with its provenance; `panel-art` crops the chosen one."""

    name = "panel-render"

    def __init__(self, part: str | None = None):
        self.part = part

    def jobs(self, ctx: Context) -> list[Job]:
        from .render_loop import RENDER_VERSION as LOOP_VERSION, render_panel
        st = ctx.store
        jobs = []
        for pid in _pass(ctx, self.part):
            req_path = st.panel_request_path(pid)
            images: list[Path] = []
            req = None
            if req_path.exists():
                req = yamlio.read_model(req_path, PanelRequest)
                images = [ctx.project.root / p for p in req.images]
            panel = _panel(ctx, pid)
            d = st.blocking_dir(pid)
            inputs = [req_path, *images, d / "layout.yaml", d / "lettered.png",
                      st.path(Dialogue), st.path(Props),
                      *(st.path(Character, c.character) for c in panel.characters)]
            version = f"panel-render@v{RENDER_VERSION}:{LOOP_VERSION}"
            if req is not None and req.screen is not None:
                # the screen's words are checked against product.yaml (Phase 4)
                version += f"+screen-v{SCREEN_VERSION}"
                inputs.append(st.path(SubjectProduct))
                if req.screen.reference_image:
                    inputs.append(ctx.project.root / req.screen.reference_image)
            jobs.append(Job(stage=self.name, key=f"{self.name}:{pid}",
                            output=st.panel_check_path(pid), produced_by=version,
                            inputs=inputs, produce=lambda pid=pid: render_panel(ctx, pid)))
        return jobs


class PanelArtStage:
    """The chosen take, cropped to its registration window: the panel's art on the page."""

    name = "panel-art-crop"

    def jobs(self, ctx: Context) -> list[Job]:
        from ..models.lettering import PanelCheck
        st = ctx.store
        ext = panel_art_ext(st.art())

        def produce(pid: str) -> Output:
            from PIL import Image
            chk = yamlio.read_model(st.panel_check_path(pid), PanelCheck)
            im = Image.open(ctx.project.root / chk.art).convert("RGB")
            im = im.crop(tuple(round(v) for v in chk.window))
            buf = io.BytesIO()
            fmt = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}.get(ext, "PNG")
            im.save(buf, format=fmt, **({"quality": 95} if fmt == "JPEG" else {}))
            return Output(buf.getvalue())

        jobs = []
        for pid in blocking_panels(ctx):
            chk_path = st.panel_check_path(pid)
            inputs = [chk_path]
            if chk_path.exists():
                chk = yamlio.read_model(chk_path, PanelCheck)
                inputs.append(ctx.project.root / chk.art)
            jobs.append(Job(stage=self.name, key=f"{self.name}:{pid}",
                            output=st.panel_raster_path(pid, ext),
                            produced_by=f"panel-art-crop@code-v{CROP_VERSION}",
                            inputs=inputs, produce=lambda pid=pid: produce(pid)))
        return jobs


GENERATIVE_STAGES = [CharacterSheetStage(),
                     PanelRequestStage("cast"), PanelRenderStage("cast"),
                     StyleRefStage(),
                     PanelRequestStage("styled"), PanelRenderStage("styled"),
                     PanelArtStage()]


def choose_take(ctx: Context, pid: str, n: int):
    """Make take `n` the panel's chosen take (free: no render, no vision) and record it in the
    manifest as the panel-render job's own output, so it stays fresh rather than pinned; the
    next `render` re-crops it."""
    from ..manifest import Manifest
    from .core import write_output
    from .render_loop import pick_take
    chk = pick_take(ctx, pid, n)
    job = next((j for j in PanelRenderStage().jobs(ctx) if j.key == f"panel-render:{pid}"),
               None)
    if job is None:
        raise ValueError(f"{pid} is not a painted panel of this look")
    manifest = Manifest.load(ctx.project)
    old = manifest.entries.get(ctx.project.rel(job.output))
    write_output(job.output, chk)
    manifest.record(ctx.project, job.output, produced_by=job.produced_by,
                    model=old.model if old else "code", inputs=job.inputs,
                    usage=old.usage if old else None, take=chk.art)
    manifest.save(ctx.project)
    return chk
