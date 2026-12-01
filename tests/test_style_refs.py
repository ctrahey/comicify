"""Character-less object panels borrow their set's look (a style reference), and screens must
stay inside the frame. No network: fake image model and fake vision."""

from __future__ import annotations

import io

from PIL import Image

from comicify import yamlio
from comicify.imaging import Imaging
from comicify.lettering.layout import Rect
from comicify.models.lettering import PanelCheck
from comicify.pipeline.core import Context, run_stages
from comicify.pipeline.direction import LookStage
from comicify.pipeline.generative import (
    PanelRequest, clear_of_faces, style_candidates, style_crop, styled_panels,
)
from comicify.pipeline.look import FontsStage, PANEL_STAGES
from comicify.compiler import size_phrase
from comicify.pipeline.render_loop import OVERSIZE, edges_cut, size_vs_plan
from comicify.render.screens import Box, plate
from comicify.store import Store

from test_generative import FakeImageModel, FakeVision, _copy
from test_phase4 import EchoModel, INSERT, LOOK


class Painter(EchoModel):
    """Sheets from text (a solid image), panels echoed from image 1."""

    def run(self, spec, args, images):
        if not images:
            return FakeImageModel.run(self, spec, args, images)
        return super().run(spec, args, images)


def test_character_less_object_panels_are_styled(tmp_path):
    project = _copy(tmp_path)
    ctx = Context(project)
    styled = styled_panels(ctx)
    assert INSERT in styled  # an insert of the watch with no character listed
    panels = Store(project).shotlist().panels
    assert all(not p.characters for p in panels if p.id in styled)
    cands = style_candidates(ctx, INSERT)
    me = next(p for p in panels if p.id == INSERT)
    order = [p.id for p in panels]
    assert cands and all(next(p for p in panels if p.id == c).set == me.set for c in cands)
    assert INSERT not in cands and not set(cands) & styled
    dist = [abs(order.index(c) - order.index(INSERT)) for c in cands]
    assert dist == sorted(dist)  # nearest first
    assert style_candidates(ctx, INSERT) == cands  # deterministic


def test_style_crop_keeps_clear_of_faces():
    assert clear_of_faces([], 800, 400) == (0.0, 0.0, 1.0, 1.0)
    box = clear_of_faces([[560, 80, 660, 200]], 800, 400)  # a face on the right
    assert box[0] == 0.0 and box[2] < 560 / 800  # the band left of it
    art = Image.new("RGB", (1000, 500), (30, 40, 50))
    data = style_crop(art, [100, 0, 900, 400], box)
    im = Image.open(io.BytesIO(data))
    assert im.format == "PNG" and max(im.size) <= 768
    assert data == style_crop(art, [100, 0, 900, 400], box)  # same bytes every time


def _run(project, model, only):
    ctx = Context(project, only=frozenset(only), imaging=Imaging(project, model),
                  vision=FakeVision())
    run_stages(ctx, [LookStage(), FontsStage(), *PANEL_STAGES])


def test_styled_insert_renders_after_its_source_and_tracks_its_bytes(tmp_path):
    project = _copy(tmp_path)
    st = Store(project, LOOK)
    source = style_candidates(Context(project), INSERT)[0]
    model = Painter()
    _run(project, model, {INSERT, source})
    style = st.panel_style_path(INSERT)
    assert style.exists()
    req = yamlio.read_model(st.panel_request_path(INSERT), PanelRequest)
    assert req.images[-1] == project.rel(style)
    n = len(req.images)
    assert f"Image {n} is a style reference only" in req.args["prompt"]
    assert "never floats on a blank" in req.args["prompt"]
    # the reference sets no scale; a composite device keeps its planned size, clear of edges
    assert "take no scale or framing from it" in req.args["prompt"]
    assert req.screen is not None and req.screen.mode == "composite"
    assert "% of the frame's width" in req.args["prompt"]
    assert "no bigger than in image 1" in req.args["prompt"]
    assert "large and clearly visible" not in req.args["prompt"]
    assert "filling the frame" not in req.args["prompt"]
    # the source's request has no style image
    src_req = yamlio.read_model(st.panel_request_path(source), PanelRequest)
    assert not any(p.endswith(".style.png") for p in src_req.images)

    calls = len(model.calls)
    _run(project, model, {INSERT, source})  # unchanged: free
    assert len(model.calls) == calls

    # a new look for the source (other bytes in its chosen art) re-renders the insert
    chk = yamlio.read_model(st.panel_check_path(source), PanelCheck)
    art = project.root / chk.art
    im = Image.open(art).convert("RGB")
    im.paste((200, 30, 30), (0, 0, im.width, im.height // 2))
    im.save(art)
    before = style.read_bytes()
    _run(project, model, {INSERT, source})
    assert style.read_bytes() != before
    assert len(model.calls) > calls  # the insert was drawn again
    ins = yamlio.read_model(st.panel_check_path(INSERT), PanelCheck)
    assert ins.roll == 1  # a new roll: the request's images changed


def test_screen_off_the_frame_is_a_staging_failure():
    r = Rect(900, 300)
    assert edges_cut([600, 40, 860, 260], r) == []
    assert edges_cut([620, 40, 899, 260], r) == ["right"]
    assert edges_cut([300, 120, 500, 300], r) == ["bottom"]
    assert edges_cut([0, 0, 900, 300], r) == ["left", "top", "right", "bottom"]


def test_a_phone_in_a_wide_short_area_lies_on_its_side():
    wide = plate("phone", Box(500, 20, 600, 260), 300)
    assert wide.body.w > wide.body.h and wide.glass.w > wide.glass.h
    assert wide.body.x >= 500 and wide.body.x + wide.body.w <= 1100
    tall = plate("phone", Box(100, 20, 200, 260), 300)
    assert tall.body.h > tall.body.w


def test_a_screen_mostly_inside_the_frame_still_reads():
    from comicify.pipeline.render_loop import visible_share
    r = Rect(900, 300)
    assert visible_share([600, 40, 860, 260], r) == 1.0
    assert 0.85 < visible_share([600, 100, 860, 330], r) < 0.9
    assert visible_share([600, 100, 1100, 400], r) < 0.5


def test_size_phrase_states_the_planned_share_and_margins():
    text = size_phrase([0.31, 0.105, 0.69, 0.895])
    assert "about 40% of the frame's width and 80% of its height" in text
    assert "left, top, right and bottom edges" in text
    flush = size_phrase([0.0, 0.2, 0.6, 1.0])  # planned against the left and bottom edges
    assert "top and right edges" in flush and "left" not in flush
    assert "edge" not in size_phrase([0.0, 0.0, 1.0, 1.0])


def test_a_screen_drawn_far_bigger_than_planned_is_measured():
    r = Rect(1000, 500)
    glass = [0.3, 0.2, 0.7, 0.8]  # 400 x 300 px planned
    assert size_vs_plan([300, 100, 700, 400], glass, r) == 1.0
    assert size_vs_plan([200, 0, 800, 450], glass, r) >= OVERSIZE  # 600 x 450: 225%
    assert size_vs_plan([300, 100, 700, 400], None, r) is None
