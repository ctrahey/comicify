"""The blocking stages (code, free, look-independent): per panel, a 3D mannequin scene and
its lettered layout.

    blocking         → assets/blocking/<panel>/figures.yaml   camera, figures, screen boxes, notes
                       assets/blocking/<panel>/layout.yaml    every letter, placed against the
                                                              projected heads (Phase 3)
    blocking-render  → assets/blocking/<panel>/clay.png        shaded gray render
                       assets/blocking/<panel>/depth.png       depth map
    lettered         → assets/blocking/<panel>/lettered.png    clay + letters at 88%: image 1
                                                              of the panel render

One solve per panel picks the camera move and the letters together (`lettering.search`):
no letter over a planned face, every listed face in frame. `figures.yaml` and
`layout.yaml` are re-derived on any shot-list edit, but their bytes change only for the
panels whose staging or words changed, so only those clays and paid renders re-run.
The renders read only their own inputs, so they are byte-reproducible.
"""

from __future__ import annotations

import hashlib
import io
import threading

from PIL import Image

from .. import yamlio
from ..blocking import Blocking, library, plan_panel, png_bytes, render_blocking
from ..blocking.plan import VERSION, shoulder_of
from ..blocking.poses import POSES_FILE
from ..lettering import shapes
from ..lettering.layout import PanelSpeech, Rect
from ..lettering.search import solve
from ..models import (
    Brief, Cast, Character, CinematographyPack, Comic, Composition, Dialogue, Props, Set,
    ShotList, SubjectProduct,
)
from ..models.lettering import PanelLayout, PlannedFace
from ..render.geometry import panel_frames
from .core import Context, Job, Output

LAYOUT_VERSION = 5
LETTERED_VERSION = 1
PLATE_VERSION = 2  # the composite insert's flat device over the clay (Phase 4)
INPUT_SHRINK = 0.88  # the render's input letters are drawn smaller, so its copies fall under ours
INPUT_WIDTH = 1024
EAR_WORDS = ("ear", "head", "bud")


def _poses_digest() -> str:
    return hashlib.sha256(POSES_FILE.read_bytes()).hexdigest()[:8]


def composition(ctx: Context) -> Composition:
    st = ctx.store
    if st.path(Composition).exists():
        return st.composition()
    from .composition import character_dims, compose_plan
    return compose_plan(st.brief(), st.comic(), st.cinematography(), st.shotlist(),
                        character_dims(st), st.props(), {s: st.set(s).horizon
                                                         for s in st.set_ids()})


def blocking_panels(ctx: Context) -> list[str]:
    """Panels the generative look paints (screen inserts stay code-drawn), honoring proofs."""
    from .look import art_panels
    return art_panels(ctx)


def load_blocking(ctx: Context, panel_id: str) -> Blocking:
    return yamlio.read_model(ctx.store.blocking_dir(panel_id) / "figures.yaml", Blocking)


def load_layout(ctx: Context, panel_id: str) -> PanelLayout:
    return yamlio.read_model(ctx.store.blocking_dir(panel_id) / "layout.yaml", PanelLayout)


def speech(panel, dialogue: Dialogue | None, props: Props) -> PanelSpeech:
    worn = {p.id: any(w in f"{p.device or ''} {p.name}".lower() for w in EAR_WORDS)
            for p in props.props}
    if dialogue is None:
        return PanelSpeech(panel, [], None, worn)
    return PanelSpeech(panel, dialogue.for_panel(panel.id), dialogue.conversation_of(panel.id),
                       worn)


class BlockingStage:
    name = "blocking"

    def jobs(self, ctx: Context) -> list[Job]:
        st = ctx.store
        inputs = [st.path(ShotList), st.path(Cast), st.path(Brief), st.path(Comic),
                  st.path(CinematographyPack), st.path(Props), st.path(Dialogue),
                  *(st.path(Character, c) for c in st.character_ids()),
                  *(st.path(Set, s) for s in st.set_ids())]
        if st.path(Composition).exists():
            inputs.append(st.path(Composition))
        if st.path(SubjectProduct).exists():  # a composite insert's device plate
            inputs.append(st.path(SubjectProduct))
        shared: dict[str, object] = {}
        solved: dict[str, tuple[Blocking, PanelLayout]] = {}
        lock = threading.Lock()
        locks: dict[str, threading.Lock] = {}

        def common():
            with lock:
                if not shared:
                    shared["comp"] = composition(ctx)
                    shared["chars"] = {c: st.character(c) for c in st.character_ids()}
                    shared["groups"] = {m.id for m in st.cast().members if m.is_group}
                    shared["panels"] = {p.id: p for p in st.shotlist().panels}
                    shared["sets"] = {s: st.set(s) for s in st.set_ids()}
                    shared["dialogue"] = st.dialogue() if st.path(Dialogue).exists() else None
                    shared["props"] = st.props()
                    shared["product"] = (st.product() if st.path(SubjectProduct).exists()
                                         else None)
                    shared["frames"] = panel_frames(st.brief(), st.comic(), st.cinematography())
            return shared

        def solve_panel(pid: str) -> tuple[Blocking, PanelLayout]:
            with lock:
                lk = locks.setdefault(pid, threading.Lock())
            with lk:  # figures.yaml and layout.yaml come from one search
                if pid not in solved:
                    solved[pid] = plan_and_letter(pid, common())
                return solved[pid]

        jobs = []
        # One solve writes both files, so both carry both versions (a layout change can
        # move the camera).
        version = f"blocking@code-v{VERSION}:layout-v{LAYOUT_VERSION}:{_poses_digest()}"
        from ..product_ui import COMPOSITE_SHOTS
        panels = {p.id: p for p in st.shotlist().panels}
        for pid in blocking_panels(ctx):
            d = st.blocking_dir(pid)
            p = panels[pid]
            v = version  # a screen insert's device plate has its own version (Phase 4)
            if p.shot in COMPOSITE_SHOTS and any(pp.screen for pp in p.props):
                v += f"+plate-v{PLATE_VERSION}"
            jobs.append(Job(stage=self.name, key=f"blocking:{pid}", output=d / "figures.yaml",
                            produced_by=v, inputs=inputs,
                            produce=lambda pid=pid: Output(solve_panel(pid)[0])))
            jobs.append(Job(stage=self.name, key=f"blocking:{pid}/layout",
                            output=d / "layout.yaml",
                            produced_by=v,
                            inputs=inputs, produce=lambda pid=pid: Output(solve_panel(pid)[1])))
        return jobs


def plan_and_letter(pid: str, c: dict) -> tuple[Blocking, PanelLayout]:
    """One panel: the 3D blocking with the camera move the lettered-layout search chose."""
    from ..models.composition import PanelComposition
    panel = c["panels"][pid]
    comp = c["comp"].for_panel(pid) or PanelComposition(panel=pid, aspect=1.5)
    frame = c["frames"].get(pid)
    rect = Rect(frame.box.w, frame.box.h) if frame else Rect(comp.aspect * 400, 400)
    if frame:  # the clay frames exactly what the page shows
        comp = comp.model_copy(update={"aspect": rect.w / rect.h})
    sp = speech(panel, c["dialogue"], c["props"])
    found = {}
    shoulder = shoulder_of(panel, c["groups"])
    exempt = frozenset({shoulder}) if shoulder else frozenset()
    device = device_plate(panel, c.get("product"), c["props"], rect)

    def obstacles_for(dev):
        if dev is None:  # the letters keep off the device; the camera doesn't move it
            return []
        b = [dev.body[0] * rect.w, dev.body[1] * rect.h, dev.body[2] * rect.w,
             dev.body[3] * rect.h]
        return [PlannedFace(who=f"device:{dev.prop}", cx=(b[0] + b[2]) / 2,
                            cy=(b[1] + b[3]) / 2, r=0, stand_in=True, box=b)]

    def search(proj):
        def run(dev):
            return solve(sp, rect, lambda mv: proj.project(mv.rise, mv.pull, mv.shift),
                         obstacles_for(dev), exempt)
        found["s"] = run(device)
        if device is not None and found["s"].letters:
            # the device under the letters instead: when they don't fit beside it, or when
            # that draws it larger (a short caption over a wide insert), so its words read
            hit = _device_hit(found["s"], device, rect)
            lower = device_plate(panel, c.get("product"), c["props"], rect,
                                 below=max(L.box[3] for L in found["s"].letters) / rect.h)
            if lower is not None and (hit or _glass_area(lower) > LARGER * _glass_area(device)):
                again = run(lower)
                if not _device_hit(again, lower, rect):
                    found["s"], found["device"] = again, lower
        m = found["s"].move
        return m.rise, m.pull, m.shift

    blocking = plan_panel(panel, comp, c["chars"], c["groups"], c["sets"].get(panel.set),
                          library(), search=search)
    device = found.get("device", device)
    if device is not None:
        blocking = blocking.model_copy(update={"device": device})
    s = found["s"]
    layout = PanelLayout(
        panel=pid, version=LAYOUT_VERSION, width=round(rect.w, 2), height=round(rect.h, 2),
        shot=str(panel.shot), move=s.move, framed=s.framed, anchor=s.anchor, wrap=s.wrap,
        step=s.step, planned_overlap=round(s.hit, 1), faces=[_round(f) for f in s.faces],
        hands={w: [round(v, 1) for v in p] for w, p in s.hands.items()},
        letters=[_round(L) for L in s.letters], notes=s.notes)
    return blocking, layout


MIN_DEVICE_H = 0.3  # a device fitted under the letters keeps at least this panel height
LARGER = 1.15  # the device moves under the letters when its glass grows by this factor


def _glass_area(dev) -> float:
    g = dev.glass
    return (g[2] - g[0]) * (g[3] - g[1])


def _device_hit(sol, dev, rect: Rect) -> bool:
    from ..lettering.layout import inter
    b = [dev.body[0] * rect.w, dev.body[1] * rect.h, dev.body[2] * rect.w,
         dev.body[3] * rect.h]
    return any(inter(L.box, b) > 0 for L in sol.letters if L.kind != "sfx")


def device_plate(panel, product, props, rect: Rect, below: float | None = None):
    """A composite screen insert's device, where compose draws a code-drawn insert's device
    (`insert_screen`), as panel-normalized boxes. None for every other panel. `below`: fit
    it under the letters instead (panel heights), when they don't fit beside it."""
    from ..blocking.plan import DevicePlate
    from ..product_ui import COMPOSITE_SHOTS, screen_plan
    from ..render.geometry import insert_screen
    from ..render.screens import Box as SBox, plate
    from ..models.shotlist import Shot
    if product is None or Shot(panel.shot) not in COMPOSITE_SHOTS:
        return None
    sp = screen_plan(panel, product, props)
    if sp is None or sp.mode != "composite":
        return None
    prop = next((p for p in props.props if p.id == sp.prop), None)
    a = insert_screen(bool(panel.text), rect.w / rect.h)
    if below is not None:
        top = below + 0.02
        if 0.97 - top < MIN_DEVICE_H:
            return None
        a = type(a)(0.08, top, 0.84, 0.97 - top)
    pl = plate((prop.device if prop and prop.device else sp.device),
               SBox(a.x * rect.w, a.y * rect.h, a.w * rect.w, a.h * rect.h), rect.h)

    def n(b):
        return [round(b.x / rect.w, 4) + 0.0, round(b.y / rect.h, 4) + 0.0,
                round((b.x + b.w) / rect.w, 4) + 0.0, round((b.y + b.h) / rect.h, 4) + 0.0]
    strap = arm = None
    if pl.strap is not None:  # a watch: a short strap on a forearm reaching in from below
        bh = pl.body.h
        strap = n(SBox(pl.strap.x, pl.body.y - bh * .18, pl.strap.w, bh * 1.36))
        aw = pl.strap.w * 1.45
        cx = pl.body.x + pl.body.w / 2
        top = max(0.0, pl.body.y - bh * .55)
        arm = n(SBox(cx - aw / 2, top, aw, rect.h - top))
    return DevicePlate(prop=sp.prop, screen=sp.screen, kind=pl.kind, body=n(pl.body),
                       body_r=round(pl.body_r / rect.h, 4), glass=n(pl.glass),
                       glass_r=round(pl.glass_r / rect.h, 4), strap=strap, arm=arm)


def draw_plate(im: Image.Image, device) -> Image.Image:
    """The device drawn flat over the clay: gray strap and body, key-magenta glass."""
    from PIL import ImageDraw
    from ..product_ui import KEY_COLOR
    im = im.convert("RGB")
    W, H = im.size
    d = ImageDraw.Draw(im)

    def px(b):
        return [round(b[0] * W), round(b[1] * H), round(b[2] * W), round(b[3] * H)]
    if device.arm:  # the wearer's forearm, clay-gray like the mannequins, rounded at the top
        a = px(device.arm)
        d.rounded_rectangle(a, radius=(a[2] - a[0]) // 2, fill=(178, 178, 178),
                            outline=(120, 120, 120), width=3)
    if device.strap:
        d.rectangle(px(device.strap), fill=(112, 112, 112), outline=(40, 40, 40), width=3)
    d.rounded_rectangle(px(device.body), radius=round(device.body_r * H), fill=(70, 70, 74),
                        outline=(30, 30, 30), width=4)
    d.rounded_rectangle(px(device.glass), radius=round(device.glass_r * H), fill=KEY_COLOR)
    return im


def _round(m):
    """Round every float in a model (stable YAML bytes across platforms)."""
    data = m.model_dump()

    def r(v):
        if isinstance(v, float):
            return round(v, 2) + 0.0
        if isinstance(v, list):
            return [r(x) for x in v]
        if isinstance(v, dict):
            return {k: r(x) for k, x in v.items()}
        return v
    return type(m).model_validate(r(data))


class BlockingRenderStage:
    name = "blocking-render"

    def jobs(self, ctx: Context) -> list[Job]:
        st = ctx.store
        renders: dict[str, object] = {}
        locks: dict[str, threading.Lock] = {}
        guard = threading.Lock()

        def render(pid: str):
            with guard:
                lk = locks.setdefault(pid, threading.Lock())
            with lk:  # clay and depth come from one ray march
                if pid not in renders:
                    renders[pid] = render_blocking(load_blocking(ctx, pid))
                return renders[pid]

        def image(pid: str, name: str) -> bytes:
            data = png_bytes(getattr(render(pid), name))
            b = load_blocking(ctx, pid)
            if name == "clay" and b.device is not None:  # a composite insert's device
                buf = io.BytesIO()
                draw_plate(Image.open(io.BytesIO(data)), b.device).save(buf, format="PNG")
                data = buf.getvalue()
            return data

        jobs = []
        for pid in blocking_panels(ctx):
            d = st.blocking_dir(pid)
            plated = _has_plate(d / "figures.yaml")
            for name in ("clay", "depth"):
                version = f"blocking-render@code-v{VERSION}"
                if plated and name == "clay":
                    version += f"+plate-v{PLATE_VERSION}"
                jobs.append(Job(
                    stage=self.name, key=f"blocking-render:{pid}/{name}",
                    output=d / f"{name}.png", produced_by=version,
                    inputs=[d / "figures.yaml"],
                    produce=lambda pid=pid, name=name: Output(image(pid, name))))
        return jobs


def _has_plate(figures) -> bool:
    try:
        return figures.exists() and "\ndevice:" in figures.read_text("utf-8")
    except OSError:
        return False


def lettered_image(clay: Image.Image, layout: PanelLayout, shrink: float = INPUT_SHRINK
                   ) -> Image.Image:
    """The lettered layout as the render sees it: clay with every letter drawn ~12% smaller."""
    k = INPUT_WIDTH / layout.width
    size = (round(layout.width * k), round(layout.height * k))
    im = clay.convert("RGB").resize(size, Image.LANCZOS)
    shapes.draw(im, layout.letters, scale=shrink, k=k)
    return im


class LetteredStage:
    name = "lettered"

    def jobs(self, ctx: Context) -> list[Job]:
        st = ctx.store

        def produce(pid: str) -> Output:
            d = st.blocking_dir(pid)
            im = lettered_image(Image.open(d / "clay.png"), load_layout(ctx, pid))
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return Output(buf.getvalue())

        return [Job(stage=self.name, key=f"lettered:{pid}",
                    output=st.blocking_dir(pid) / "lettered.png",
                    produced_by=f"lettered@code-v{LETTERED_VERSION}",
                    inputs=[st.blocking_dir(pid) / "clay.png",
                            st.blocking_dir(pid) / "layout.yaml"],
                    produce=lambda pid=pid: Output(produce(pid).content))
                for pid in blocking_panels(ctx)]


def _dialogue_stage():
    from .dialogue import DialogueStage
    return DialogueStage()


BLOCKING_STAGES = [_dialogue_stage(), BlockingStage(), BlockingRenderStage(), LetteredStage()]
