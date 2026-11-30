"""Generative look stages (art pack `method: generative`): sheets, compiled requests, panels.

    character-sheet → assets/<look>/characters/<id>/sheet.png       text-to-image, frozen
    panel-request   → assets/<look>/panels/<panel>.request.yaml     code: compiled prompt + inputs
    panel-render    → assets/<look>/panels/<panel>.check.yaml       render from the lettered
                      (+ panels/takes/<panel>-<n>[-raw].jpg)        layout, remove its lettering,
                                                                    register, vision, letters,
                                                                    retry ≤3, pass or flag
    panel-art-crop  → assets/<look>/panels/<panel>.jpg               the chosen take, registered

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
REQUEST_VERSION = 4
RENDER_VERSION = 2
CROP_VERSION = 1
PANEL_WIDTH = 1280  # requested; the model picks a nearby size of the same aspect
PANEL_MAX_SIDE = 1600


class PanelRequest(Model):
    """Exactly what the panel render sends (minus image bytes): reviewable before paying."""

    panel: str
    model: str
    args: dict
    images: list[str] = Field(description="Project-relative input images, in order: clay, sheets.")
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
    compiled = panel_prompt(
        panel, characters={c: chars[c] for c in cast}, art=art,
        set_=st.set(panel.set) if st.path(Set, panel.set).exists() else None, props=props,
        comp=comp, groups=_groups(ctx), ref_index=ref_index,
        placeholders=[(b.role, b.name) if b.name else b.role for b in blocking.boxes], screens=screens, lettered=lettered,
        screen=screen)
    first = st.blocking_dir(pid) / ("lettered.png" if lettered else "clay.png")
    images = [first, *(st.character_sheet_path(c) for c in cast)]
    args = {"prompt": compiled.prompt, "image_size": panel_size(blocking.aspect),
            "num_images": 1}
    return PanelRequest(panel=pid, model=spec.name, args=args,
                        images=[ctx.project.rel(p) for p in images], notes=notes,
                        screen=rscreen)


class PanelRequestStage:
    name = "panel-request"

    def jobs(self, ctx: Context) -> list[Job]:
        st = ctx.store
        version = (f"panel-request@v{REQUEST_VERSION}:{template_digest(PANEL_TEMPLATE)}"
                   f"+{request_digest_inputs()}")
        cache: dict[str, Composition] = {}

        def produce(pid: str) -> Output:
            comp = cache.setdefault("c", composition(ctx))
            return Output(compile_request(ctx, pid, comp))

        jobs = []
        for pid in blocking_panels(ctx):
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

    def jobs(self, ctx: Context) -> list[Job]:
        from .render_loop import RENDER_VERSION as LOOP_VERSION, render_panel
        st = ctx.store
        jobs = []
        for pid in blocking_panels(ctx):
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


GENERATIVE_STAGES = [CharacterSheetStage(), PanelRequestStage(), PanelRenderStage(),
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
