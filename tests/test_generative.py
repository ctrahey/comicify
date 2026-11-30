"""Phase 1: 3D blocking, compiled prompts, character sheets and panel renders (no network)."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
from pathlib import Path

import pytest
from PIL import Image

from comicify import yamlio
from comicify.blocking import Blocking, library, plan_panel, resolve
from comicify.compiler import panel_prompt, sheet_prompt
from comicify.imaging import Imaging, Media, ProviderResult
from comicify.models import ShotList
from comicify.pipeline.blocking import BLOCKING_STAGES, composition
from comicify.pipeline.core import Context, run_stages
from comicify.pipeline.direction import LookStage
from comicify.pipeline.generative import compile_request
from comicify.pipeline.look import FontsStage, PANEL_STAGES
from comicify.project import Project
from comicify.render.backends import FontMode
from comicify.render.run import render
from comicify.pipeline.vision import CharacterCheck, Check, CheckScreen
from comicify.store import Store
from comicify.usage import Usage

FIXTURE = Path(__file__).parent / "fixtures" / "tortoise-hare"
SNAPSHOTS = Path(__file__).parent / "snapshots"
LOOK = "ink-flat"
PANELS = frozenset({"wake-me-command", "tortoise-strolls-by"})


class FakeImageModel:
    """Returns a small solid image per request (JPEG for Seedream, PNG otherwise)."""

    provider = "fal"

    def __init__(self):
        self.calls: list[tuple[str, dict, list[str]]] = []

    def run(self, spec, args, images):
        self.calls.append((spec.name, args, [i.digest for i in images]))
        h = hashlib.sha256(json.dumps([spec.endpoint, args, [i.digest for i in images]],
                                      sort_keys=True).encode()).digest()
        im = Image.new("RGB", (64, 40), tuple(h[:3]))
        buf = io.BytesIO()
        jpeg = spec.ext == ".jpg"
        im.save(buf, format="JPEG" if jpeg else "PNG")
        return ProviderResult([Media(buf.getvalue(), "image/jpeg" if jpeg else "image/png")],
                              request_id=f"req-{len(self.calls)}", seed=1)


class FakeVision:
    """No faces found; every finished panel passes (or follows a script of verdicts)."""

    def __init__(self, verdicts=None, regions=None):
        self.faces_calls, self.verify_calls, self.screens = [], [], []
        self.verdicts = list(verdicts or [])
        self.regions = regions or (lambda image, cast: [])

    def faces(self, image, cast, devices, second_look=()):
        self.faces_calls.append(hashlib.sha256(image).hexdigest())
        return self.regions(image, cast), Usage()

    def verify(self, image, cast, lines, groups, screen=None):
        self.verify_calls.append(hashlib.sha256(image).hexdigest())
        self.screens.append(screen)
        if self.verdicts:
            return self.verdicts.pop(0), Usage()
        base = dict(characters=[CharacterCheck(who=c.id, count=1, face_hidden_by_lettering=False)
                                for c in cast], other_people=0, ghost_balloons=False,
                    stray_lettering=False, notes="")
        if screen is not None:  # reads the screen exactly as listed
            return CheckScreen(**base, screen_legible=True,
                               screen_text=list(screen["texts"])), Usage()
        return Check(**base), Usage()


def _copy(tmp_path: Path, name: str = "comic") -> Project:
    shutil.copytree(FIXTURE, tmp_path / name)
    project = Project.locate(tmp_path / name)
    st = Store(project)
    d = st.direction()
    yamlio.write_model(st.path(type(d)), d.model_copy(update={
        "art": d.art.model_copy(update={"id": LOOK})}))
    run_stages(Context(project), [LookStage()])
    return project


@pytest.fixture
def project(tmp_path) -> Project:
    return _copy(tmp_path)


def _run(project: Project, model: FakeImageModel, only=PANELS, vision=None):
    ctx = Context(project, only=only, imaging=Imaging(project, model),
                  vision=vision or FakeVision())
    return run_stages(ctx, [LookStage(), FontsStage(), *PANEL_STAGES])


def _set_expression(project: Project, panel_id: str, character: str, expression: str):
    st = Store(project)
    sl = st.shotlist()
    for p in sl.panels:
        if p.id == panel_id:
            for c in p.characters:
                if c.character == character:
                    c.expression = expression
    yamlio.write_model(st.path(ShotList), sl)


# --- poses ------------------------------------------------------------------------------


def test_pose_library_resolves_free_text_poses():
    lib = library()
    assert resolve("standing", "standing").how == "exact"
    assert resolve("napping", "standing").name == "lying"  # implies its own stance
    assert resolve("sprinting-while-tapping-watch", "standing").name == "running"
    assert resolve("talking-into-watch", "standing").name == "standing-wrist-up"
    assert resolve("talking-into-watch", "sitting").name == "sitting-phone"
    assert resolve("lined-up-watching", "standing").name == "standing"
    assert resolve("reclining-talking-into-watch", "sitting").name == "reclining-wrist"
    assert resolve("lounging-under-tree", "standing").name == "reclining"
    for name in lib.names():
        assert resolve(name, lib[name].stance).name == name


def test_unknown_pose_falls_back_by_stance_and_is_noted(project):
    m = resolve("moonwalking", "crouching")
    assert (m.name, m.how) == ("crouching", "fallback")
    st = Store(project)
    panel = next(p for p in st.shotlist().panels if p.id == "wake-me-command")
    panel.characters[0].pose = "moonwalking"
    b = plan_panel(panel, composition(Context(project)).for_panel(panel.id),
                   {c: st.character(c) for c in st.character_ids()})
    assert b.figures[0].pose == "standing"
    assert any("unknown pose 'moonwalking'" in n for n in b.notes)


# --- blocking -----------------------------------------------------------------------------


def test_blocking_is_byte_reproducible(tmp_path):
    a, b = _copy(tmp_path, "a"), _copy(tmp_path, "b")
    for p in (a, b):
        run_stages(Context(p, only=PANELS), [LookStage(), *BLOCKING_STAGES])
    for pid in PANELS:
        for name in ("figures.yaml", "clay.png", "depth.png"):
            fa = Store(a).blocking_dir(pid) / name
            fb = Store(b).blocking_dir(pid) / name
            assert fa.read_bytes() == fb.read_bytes(), (pid, name)
    blk = yamlio.read_model(Store(a).blocking_dir("tortoise-strolls-by") / "figures.yaml",
                            Blocking)
    assert {f.character for f in blk.figures} == {"hare", "tortoise", "onlookers"}
    assert all(f.box and f.head for f in blk.figures)
    assert {f.character: f.body for f in blk.figures}["tortoise"] == "quadruped"
    clay = Image.open(Store(a).blocking_dir("tortoise-strolls-by") / "clay.png")
    assert clay.size == (blk.width, blk.height)


# --- the compiler -------------------------------------------------------------------------


def _snapshot(name: str, text: str):
    path = SNAPSHOTS / name
    if not path.exists():  # first run writes the snapshot; review it, then commit it
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert text == path.read_text(encoding="utf-8")


def test_compiled_prompts_match_snapshots(project):
    run_stages(Context(project, only=PANELS), [LookStage(), *BLOCKING_STAGES])
    ctx = Context(project, look=LOOK)
    for pid in sorted(PANELS):
        req = compile_request(ctx, pid)
        _snapshot(f"panel-render--{pid}.txt", req.args["prompt"] + "\n")
        assert req.images[0].endswith(f"blocking/{pid}/lettered.png")
        prompt = req.args["prompt"]
        assert prompt.startswith("Image 1 is a lettered comic layout")
        assert "Add no other lettering" in prompt
        assert "Meadow Race Course" in prompt  # the set is always named
    st = Store(project, LOOK)
    _snapshot("character-sheet--hare.txt",
              sheet_prompt(st.character("hare"), st.art()).prompt + "\n")


def test_compiler_rules(project):
    st = Store(project, LOOK)
    chars = {c: st.character(c) for c in st.character_ids()}
    panel = next(p for p in st.shotlist().panels if p.id == "wake-me-command")
    kw = dict(characters=chars, art=st.art(), set_=st.set(panel.set), props={}, comp=None,
              groups={"onlookers"}, ref_index={"hare": 2, "tortoise": 3, "onlookers": 4})
    close = panel.model_copy(update={"shot": "close-up"})
    assert "seen from the chest up" in panel_prompt(close, **kw).prompt
    ecu = panel.model_copy(update={"shot": "extreme-close-up"})
    assert "chest up" not in panel_prompt(ecu, **kw).prompt
    assert "exactly one character in this panel: The Hare." in panel_prompt(panel, **kw).prompt
    assert "gray boxes" not in panel_prompt(panel, **kw).prompt
    assert "gray boxes" in panel_prompt(panel, placeholders=["seat"], **kw).prompt
    partial = panel.model_copy(deep=True)
    partial.characters[0].visible = "partial"
    text = panel_prompt(partial, **kw).prompt
    assert "only part of The Hare is visible" in text and "from image 2" in text


# --- stages -------------------------------------------------------------------------------


def test_generative_stages_render_proof_pages(project):
    model = FakeImageModel()
    _run(project, model)
    st = Store(project, LOOK)
    sheets = [c for c, *_ in model.calls if c == "flux-klein"]
    panels = [c for c, *_ in model.calls if c == "seedream-5-flash-edit"]
    # hare, tortoise, onlookers; two panels, each rendered once and its lettering removed
    assert len(sheets) == 3 and len(panels) == 4
    for pid in PANELS:
        assert st.panel_raster_path(pid, ".jpg").exists()
        assert st.panel_check_path(pid).exists()
        req = yamlio.loads(st.panel_request_path(pid).read_text())
        assert req["images"][0].endswith("lettered.png")
    strolls = next(a for c, a, _ in model.calls
                   if c == "seedream-5-flash-edit" and "Tortoise" in a["prompt"])
    assert strolls["prompt"].startswith("Image 1 is a lettered comic layout")
    assert sum("Remove every speech balloon" in a["prompt"] for _, a, _ in model.calls) == 2
    for cid in ("hare", "tortoise", "onlookers"):
        assert st.character_sheet_path(cid).exists()
    out = render(project, LOOK, ["svg", "png"], FontMode.OUTLINE)
    svg = next(f for f in out.files if f.suffix == ".svg").read_text()
    assert "data:image/jpeg;base64," in svg
    assert not any("wake-me-command" in m for m in out.missing_assets)


def test_unchanged_rerender_makes_no_calls_and_is_byte_identical(project):
    model, vision = FakeImageModel(), FakeVision()
    _run(project, model, vision=vision)
    first = render(project, LOOK, ["png"], FontMode.OUTLINE)
    n, v = len(model.calls), len(vision.faces_calls) + len(vision.verify_calls)
    _run(project, model, vision=vision)
    assert len(model.calls) == n
    assert len(vision.faces_calls) + len(vision.verify_calls) == v
    again = render(project, LOOK, ["png"], FontMode.OUTLINE)
    for a, b in zip(first.files, again.files):
        assert a.read_bytes() == b.read_bytes()


def test_changing_one_expression_rerenders_only_that_panel(project):
    model = FakeImageModel()
    _run(project, model)
    st = Store(project, LOOK)
    before = {pid: st.panel_raster_path(pid, ".jpg").read_bytes() for pid in PANELS}
    clay = {pid: (st.blocking_dir(pid) / "clay.png").read_bytes() for pid in PANELS}
    n = len(model.calls)
    _set_expression(project, "wake-me-command", "hare", "annoyed")
    _run(project, model)
    new = model.calls[n:]
    assert [c for c, *_ in new] == ["seedream-5-flash-edit"] * 2  # the render + its removal
    assert "annoyed expression" in new[0][1]["prompt"]
    assert st.panel_raster_path("wake-me-command", ".jpg").read_bytes() != \
        before["wake-me-command"]
    assert st.panel_raster_path("tortoise-strolls-by", ".jpg").read_bytes() == \
        before["tortoise-strolls-by"]
    for pid in PANELS:  # staging didn't change, so neither did the clay
        assert (st.blocking_dir(pid) / "clay.png").read_bytes() == clay[pid]
