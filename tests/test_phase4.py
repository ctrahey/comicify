"""Phase 4: product UI front and center (no network).

Screens reach the prompt as their words only; inserts composite the exact screen into the
painted art; verify reads the screen and code compares it with product.yaml; the screen and
feature lints."""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from comicify import yamlio
from comicify.imaging import Imaging, Media, ProviderResult
from comicify.lettering.layout import Rect
from comicify.models import ShotList, SubjectProduct
from comicify.models.lettering import PanelCheck
from comicify.models.product import Screen, ScreenElement
from comicify.pipeline.blocking import load_blocking
from comicify.pipeline.core import Context, run_stages
from comicify.pipeline.direction import LookStage
from comicify.pipeline.generative import compile_request
from comicify.pipeline.look import FontsStage, PANEL_STAGES, art_panels
from comicify.pipeline.vision import CharacterCheck, CheckScreen
from comicify.product_ui import (
    compare_screen, composite_screen, feature_findings, key_mask, preflight, screen_findings,
    screen_plan, screen_texts, screen_ui, screens_by_id, ui_words,
)
from comicify.stages.editorial import lint
from comicify.store import Store
from comicify.usage import Usage

from test_generative import FakeImageModel, FakeVision, _copy

INSERT = "sprint-now-screen"  # the fixture's screen insert (win-window-alarm)
LOOK = "ink-flat"


@pytest.fixture
def project(tmp_path):
    return _copy(tmp_path)


def _product(project) -> SubjectProduct:
    return Store(project).product()


def _panel(project, pid):
    return next(p for p in Store(project).shotlist().panels if p.id == pid)


# --- product.yaml ---------------------------------------------------------------------------


def test_notes_inside_content_get_their_own_field():
    e = ScreenElement.model_validate({"kind": "text", "label": "Project",
                                      "content": "12 Elm St (only open)"})
    assert (e.content, e.note) == ("12 Elm St", "only open")
    for keep in ("Total (USD)", "Finish 4:58 (99%)", "Pro (beta)"):
        assert ScreenElement.model_validate({"kind": "text", "content": keep}).content == keep
    s = Screen.model_validate({"id": "inv", "device": "phone (companion app)",
                               "purpose": "internal reminder", "title": "Bills",
                               "elements": [{"kind": "button", "label": "Pay", "tone": "accent"},
                                            {"kind": "button", "label": "Later"},
                                            e.model_dump()]})
    assert s.primary_action.label == "Pay"
    words = " ".join(ui_words(s))
    assert "'Bills' as the title bar" in words and "'Pay' button" in words
    assert "only open" not in words and "internal reminder" not in words
    assert "12 Elm St" in words
    assert [t.text for t in screen_texts(s)] == ["Bills", "Pay", "Later", "Project",
                                                  "12 Elm St"]


# --- the rule: composite vs drawn ---------------------------------------------------------------


def test_screen_plan_rule(project):
    product = _product(project)
    ins = screen_plan(_panel(project, INSERT), product)
    assert (ins.mode, ins.legible, ins.screen) == ("composite", True, "win-window-alarm")
    med = screen_plan(_panel(project, "wake-me-command"), product)
    assert (med.mode, med.legible) == ("drawn", False)
    close = _panel(project, "shop-now")
    assert screen_plan(close, product).legible and screen_plan(close, product).mode == "drawn"
    # an author's reference image is copied exactly, whatever the shot
    ref = product.model_copy(update={"screens": [
        s.model_copy(update={"reference_image": "ref/alarm.png"}) if s.id == "alarm-armed" else s
        for s in product.screens]})
    assert screen_plan(_panel(project, "wake-me-command"), ref).mode == "composite"
    # a device the shot list scales up must be legible
    p = _panel(project, "wake-me-command")
    p.props[0].placement = {"x": .5, "y": .5, "scale": 1.6}
    p = type(p).model_validate(p.model_dump())
    assert screen_plan(p, product).legible


def test_only_on_screen_words_reach_the_prompt(project):
    run_stages(Context(project, only=frozenset({"wake-me-command", INSERT})),
               [LookStage(), *PANEL_STAGES[:5]])
    ctx = Context(project, look=LOOK)
    drawn = compile_request(ctx, "wake-me-command")
    prompt = drawn.args["prompt"]
    assert "'Wake when win-able' as the heading" in prompt
    assert "set the win-window alarm before napping" not in prompt  # the purpose note
    assert drawn.screen.mode == "drawn" and drawn.screen.glass is None
    comp = compile_request(ctx, INSERT)
    p = comp.args["prompt"]
    assert "solid magenta (#FF00FF)" in p and "the screen stays blank magenta" in p
    assert "SPRINT NOW" not in p and "4:58" not in p  # no screen words for a composite
    assert comp.screen.mode == "composite" and len(comp.screen.glass) == 4


def test_composite_insert_is_painted_with_a_key_screen_in_image_1(project):
    st = Store(project)  # the insert's device line repeats its screen (the shot list's own
    sl = st.shotlist()   # rule says not to): drop it, so the caption alone sits above
    for p in sl.panels:
        if p.id == INSERT:
            p.text = [t for t in p.text if t.kind != "device"]
    yamlio.write_model(st.path(ShotList), sl)
    ctx = Context(project, look=LOOK, only=frozenset({INSERT}))
    assert INSERT in art_panels(ctx)
    run_stages(ctx, [LookStage(), *PANEL_STAGES[:5]])
    st = Store(project, LOOK)
    b = load_blocking(ctx, INSERT)
    assert b.device and b.device.screen == "win-window-alarm"
    lettered = Image.open(st.blocking_dir(INSERT) / "lettered.png")
    g = b.device.glass
    W, H = lettered.size
    m = key_mask(lettered.crop((round(g[0] * W) + 4, round(g[1] * H) + 4,
                                round(g[2] * W) - 4, round(g[3] * H) - 4)))
    assert m.mean() > 0.6  # the letters keep off the glass
    from comicify.pipeline.blocking import load_layout
    from comicify.lettering.layout import inter
    layout = load_layout(ctx, INSERT)
    body = [b.device.body[0] * layout.width, b.device.body[1] * layout.height,
            b.device.body[2] * layout.width, b.device.body[3] * layout.height]
    assert all(inter(L.box, body) == 0 for L in layout.letters if L.kind != "sfx")


# --- compositing -------------------------------------------------------------------------------


def _key_art(size=(400, 300), glass=(150, 100, 250, 200), occlude=None):
    im = Image.new("RGB", size, (90, 140, 60))
    a = np.asarray(im).copy()
    x0, y0, x1, y1 = glass
    a[y0:y1, x0:x1] = (255, 0, 255)
    if occlude:  # a paw over part of the screen
        ox0, oy0, ox1, oy1 = occlude
        a[oy0:oy1, ox0:ox1] = (200, 170, 140)
    return Image.fromarray(a)


def _raster(w, h):
    return Image.new("RGB", (w, h), (10, 20, 200))


def test_composite_fills_the_drawn_screen_shape_only():
    art = _key_art(occlude=(220, 160, 260, 210))
    rect = Rect(400, 300)
    glass = [140 / 400, 95 / 300, 245 / 400, 205 / 300]  # planned near the drawn one
    out, found, note = composite_screen(art, [0, 0, 400, 300], rect, glass, _raster)
    assert found is not None and "composited" in note
    a = np.asarray(out)
    assert tuple(a[150, 180]) == (10, 20, 200)  # screen filled
    assert tuple(a[180, 240]) == (200, 170, 140)  # the paw stays on top
    assert tuple(a[50, 50]) == (90, 140, 60)  # the scene is untouched
    assert not key_mask(out).any()


def test_composite_ignores_key_colored_dots_beside_the_screen():
    # a circuit backdrop's magenta dots near the screen: the screen's box (and so where
    # its words are centered) stays the drawn screen's, not stretched out to the dots
    a = np.asarray(_key_art()).copy()
    for x in range(262, 300, 9):
        for y in range(105, 195, 30):
            a[y:y + 4, x:x + 4] = (255, 0, 255)
    art = Image.fromarray(a)
    glass = [150 / 400, 100 / 300, 250 / 400, 200 / 300]
    out, found, _ = composite_screen(art, [0, 0, 400, 300], Rect(400, 300), glass, _raster)
    assert found is not None and found[2] * 400 <= 252
    o = np.asarray(out)
    assert tuple(o[150, 200]) == (10, 20, 200)  # screen filled
    assert tuple(o[106, 263]) == (255, 0, 255)  # a dot is art, left as drawn


def test_composite_without_key_color_places_the_screen_as_planned():
    art = Image.new("RGB", (400, 300), (90, 140, 60))
    out, found, note = composite_screen(art, [0, 0, 400, 300], Rect(400, 300),
                                        [.4, .4, .6, .6], _raster)
    assert found is None and "placed where planned" in note
    assert tuple(np.asarray(out)[150, 200]) == (10, 20, 200)


class EchoModel(FakeImageModel):
    """Returns its image 1 (the lettered layout, key screen included) as the render: a model
    that keeps the screen blank exactly as asked."""

    def run(self, spec, args, images):
        self.calls.append((spec.name, args, [i.digest for i in images]))
        im = Image.open(io.BytesIO(images[0].data)).convert("RGB")
        buf = io.BytesIO()
        jpeg = spec.ext == ".jpg"
        im.save(buf, format="JPEG" if jpeg else "PNG", quality=95)
        return ProviderResult([Media(buf.getvalue(), "image/jpeg" if jpeg else "image/png")],
                              request_id=f"req-{len(self.calls)}", seed=1)


def _render(project, model, vision, only=frozenset({INSERT})):
    ctx = Context(project, only=only, imaging=Imaging(project, model), vision=vision)
    run_stages(ctx, [LookStage(), FontsStage(), *PANEL_STAGES])
    return yamlio.read_model(Store(project, LOOK).panel_check_path(next(iter(only))),
                             PanelCheck)


def test_insert_renders_with_the_exact_screen_and_replays_free(project):
    model, vision = EchoModel(), FakeVision()
    chk = _render(project, model, vision)
    assert chk.status == "pass", chk.attempts[0].problems
    a = chk.attempts[0]
    assert a.screen and a.screen.endswith("-screen.jpg") and chk.art == a.screen
    assert any("composited" in n for n in a.notes)
    assert vision.screens[-1]["id"] == "win-window-alarm"
    assert "Makes the alarm rule legible" in vision.screens[-1]["notes"][0]
    st = Store(project, LOOK)
    art = Image.open(project.root / chk.art)
    assert key_mask(art).mean() < 0.002  # the key color is gone
    crop = st.panel_raster_path(INSERT, ".jpg")
    first = crop.read_bytes()
    calls = (len(model.calls), len(vision.verify_calls))
    _render(project, model, vision)  # unchanged: no calls, identical bytes
    assert (len(model.calls), len(vision.verify_calls)) == calls
    assert crop.read_bytes() == first


def _screen_verdict(text, wrong=()):
    return CheckScreen(characters=[], other_people=0, ghost_balloons=False,
                       stray_lettering=False, notes="", screen_legible=True,
                       screen_text=list(text), screen_text_wrong=list(wrong))


class ScriptedScreens(FakeVision):
    def __init__(self, readings):
        super().__init__()
        self.readings = list(readings)

    def verify(self, image, cast, lines, groups, screen=None):
        self.verify_calls.append(image)
        self.screens.append(screen)
        return _screen_verdict(self.readings.pop(0)), Usage()


def test_wrong_screen_text_earns_one_reroll_then_flags(project):
    bad = ["SPRINT NOW!", "Hare @ max", "Finish 4:58 (99%)", "Tortoise @ avg",
           "Finish 5:00 (100%)", "Margin: 0:02", "Shop"]  # a button from sneaker-ad
    good = bad[:-1]
    chk = _render(project, EchoModel(), ScriptedScreens([bad, good]))
    assert chk.status == "pass" and chk.chosen == 2
    assert any("belongs to screen 'sneaker-ad'" in p for p in chk.attempts[0].problems)
    project2 = _copy(project.root.parent, "again")
    chk = _render(project2, EchoModel(), ScriptedScreens([bad, bad, good]))
    assert chk.status == "flagged" and len(chk.attempts) == 2  # one re-roll, not two
    assert "screen" in chk.note


# --- comparing the reading with product.yaml -------------------------------------------------


def test_compare_screen_catches_what_vision_lets_through(project):
    product = _product(project)
    s = screens_by_id(product)["win-window-alarm"]
    ok = ["SPRINT NOW!", "Hare @ max", "Finish 4:58 (99%)", "Tortoise @ avg",
          "Finish 5:00 (100%)", "Margin: 0:02"]
    assert compare_screen(ok, s, product, legible=True).problems == []
    misspelt = [x.replace("Tortoise", "Tortiose") for x in ok]
    assert any("reads 'tortiose" in p for p in compare_screen(misspelt, s, product,
                                                               legible=True).problems)
    missing = compare_screen(ok[:-1], s, product, legible=True).problems
    assert missing == ["screen: 'Margin: 0:02' missing"]
    assert compare_screen(ok[:-1], s, product, legible=False).problems == []
    dup = compare_screen(ok + ["Margin: 0:02"], s, product, legible=True).problems
    assert dup == ["screen: 'Margin: 0:02' appears twice"]
    other = compare_screen(ok + ["Wake when win-able"], s, product, legible=False).problems
    assert other == ["screen: 'Wake when win-able' belongs to screen 'alarm-armed'"]
    note = compare_screen(ok + ["Hare's max-pace finish just beats the Tortoise"], s, product,
                          legible=True).problems
    assert any("author note" in p for p in note)
    assert compare_screen([], s, product, legible=True).problems
    wrapped = ok[:-1] + ["Margin:", "0:02"]  # one field read as two lines
    assert compare_screen(wrapped, s, product, legible=True).problems == []
    assert compare_screen([], s, product, legible=False).problems == []
    assert compare_screen(ok, s, product, legible=True, wrong=["internal reminder"]).problems


# --- lints ----------------------------------------------------------------------------------


def test_screen_lint_blocks_a_description_naming_another_screen(project):
    st = Store(project)
    assert screen_findings(st.shotlist().panels, st.product(), st.props()) == []
    sl = st.shotlist()
    for p in sl.panels:
        if p.id == "wake-me-command":
            p.description = "The Hare taps the Shop button on his watch (sneaker-ad)."
        if p.id == "neck-and-neck":
            p.description = "The watch still reads 'Wake when win-able'."
    yamlio.write_model(st.path(ShotList), sl)
    blocking, _ = preflight(Store(project))
    msgs = " | ".join(f.problem for f in blocking)
    assert "names screen 'sneaker-ad' but the prop shows 'alarm-armed'" in msgs
    assert "'Shop' button" in msgs
    assert "quotes 'Wake when win-able' from screen 'alarm-armed' but no prop" in msgs
    assert all(f.blocking for f in blocking)
    notes = [n for n in lint(Store(project)) if n.id.startswith("screen-")]
    assert notes and all("blocks rendering" in n.problem for n in notes)


def test_screen_lint_ignores_a_quoted_word_inside_a_longer_screen_text(project):
    """A label quoted in a scene with no device ("the node strip lights 'Parse'") is not the
    chart that happens to contain the word; a whole one-word screen text still counts."""
    st = Store(project)
    product = st.product().model_copy(deep=True)
    product.screens.append(Screen(id="flow-chart", device="phone", purpose="the flow", elements=[
        ScreenElement(kind="chart", content="Email > Vendor > Parse > Review"),
        ScreenElement(kind="button", label="Approve")]))
    sl = st.shotlist()
    panel = next(p for p in sl.panels if not any(pp.screen for pp in p.props))
    panel.description = "A glowing strip; the node 'Parse' lights up, then 'Review'."
    assert screen_findings([panel], product, st.props()) == []
    panel.description = "A glowing strip; a big 'Approve' sign lights up."
    found = screen_findings([panel], product, st.props())
    assert [f.problem for f in found] == [
        f"{panel.id}: the description quotes 'Approve' from screen 'flow-chart' but no prop "
        "shows a screen."]
    panel.description = "The strip reads 'Vendor > Parse'."  # a phrase from the chart
    assert screen_findings([panel], product, st.props())


def test_feature_beats_must_show_their_screen(project):
    st = Store(project)
    found = feature_findings(st.story(), st.shotlist().panels, st.product())
    beats = {f.targets[0] for f in found}
    shown = {p.beat for p in st.shotlist().panels for pp in p.props if pp.screen}
    for f in found:
        assert not f.blocking and "screen" in f.problem
    feats = {f.id: set(f.screens) for f in st.product().features}
    for b in st.story().beats:  # exactly the beats whose panels lack every feature screen
        panels = [p for p in st.shotlist().panels if p.beat == b.id]
        seen = {pp.screen for p in panels for pp in p.props if pp.screen}
        expect = any(feats.get(f) and not (feats[f] & seen) for f in b.features)
        assert (b.id in beats) == expect, b.id
    assert shown  # the fixture shows some screens


def test_screen_ui_wording(project):
    product = _product(project)
    s = screens_by_id(product)["win-window-alarm"]
    plan = screen_plan(_panel(project, "wake-me-command"), product)
    text = screen_ui(s, plan.__class__(**{**plan.__dict__, "screen": s.id}))
    assert "'SPRINT NOW!' notification" in text and "nothing is written on the screen" in text
    assert "rule legible" not in text


def test_compare_screen_tolerates_misreads_occlusion_and_small_screens(project):
    from comicify.product_ui import misread
    product = _product(project)
    s = screens_by_id(product)["win-window-alarm"]
    ok = ["SPRINT NOW!", "Hare @ max", "Finish 4:58 (99%)", "Tortoise @ avg",
          "Finish 5:00 (100%)", "Margin: 0:02"]
    # one letter off in a long word: a misread, noted, not failed
    one = [x.replace("Tortoise", "Tortoisc") for x in ok]
    r = compare_screen(one, s, product, legible=True)
    assert r.problems == [] and any("one letter off" in n for n in r.notes)
    assert misread("lantern works ltd", "lantern wonks ltd")
    assert not misread("lantern works ltd", "lantern wonks lid")  # two words in three
    assert not misread("oak", "oat")  # short words: another word
    assert not misread("total $150", "total $450")  # a changed amount is wrong
    # a changed number never passes
    wrong_num = [x.replace("4:58", "4:59") for x in ok]
    assert compare_screen(wrong_num, s, product, legible=True).problems
    # another screen's words never pass, near or exact
    assert compare_screen(ok + ["Wake when win-able"], s, product, legible=True).problems
    # a medium shot's small drawn screen: garbled words are noted, not failed
    garbled = [x.replace("Tortoise", "Tortiose") for x in ok]
    assert compare_screen(garbled, s, product, legible=False).problems == []
    assert compare_screen(garbled, s, product, legible=True).problems
    # a repeated notification of two words or fewer on a drawn screen is a note
    rep = compare_screen(ok + ["SPRINT NOW!"], s, product, legible=True)
    assert rep.problems == [] and any("twice" in n for n in rep.notes)


def test_compare_screen_on_an_exact_composite(project):
    product = _product(project)
    s = screens_by_id(product)["win-window-alarm"]
    ok = ["SPRINT NOW!", "Hare @ max", "Finish 4:58 (99%)", "Tortoise @ avg",
          "Finish 5:00 (100%)", "Margin: 0:02"]
    thumb = ok[:-1]  # a thumb over the last line
    r = compare_screen(thumb, s, product, legible=True, exact=True, hidden=["Margin: 0:02"])
    assert r.problems == [] and any("hidden" in n for n in r.notes)
    cut = [x.replace("Tortoise @ avg", "Tortoise @ av") for x in ok]
    assert compare_screen(cut, s, product, legible=True, exact=True).problems == []
    # mostly covered: the screen doesn't read, whatever pasted under the hand
    mostly = compare_screen(["SPRINT NOW!"], s, product, legible=True, exact=True,
                            hidden=ok[1:])
    assert any("mostly hidden" in p for p in mostly.problems)
    # words drawn on top of the paste still fail
    assert compare_screen(ok + ["Wake when win-able"], s, product, legible=True,
                          exact=True).problems
    assert compare_screen(ok + ["Margin: 0:02"], s, product, legible=True,
                          exact=True).problems


def test_composite_cut_by_the_frame_lays_the_screen_out_in_its_visible_part():
    art = _key_art(glass=(150, 100, 250, 290))  # drawn past the crop's bottom (y 250)
    sizes = []

    def raster(w, h):
        sizes.append((w, h))
        return _raster(w, h)
    out, found, note = composite_screen(art, [0, 0, 400, 250], Rect(400, 250),
                                        [150 / 400, 100 / 250, 250 / 400, 1.0], raster)
    assert found is not None and "visible part" in note
    assert sizes[-1][1] <= 250 - 100 + 3  # the screen's layout ends at the frame
    assert tuple(np.asarray(out)[200, 200]) == (10, 20, 200)


def test_composite_follows_a_screen_drawn_past_its_search_area():
    art = _key_art(size=(600, 300), glass=(150, 100, 420, 200))  # far wider than planned
    glass = [150 / 600, 100 / 300, 250 / 600, 200 / 300]
    out, found, note = composite_screen(art, [0, 0, 600, 300], Rect(600, 300), glass, _raster)
    assert found is not None and found[2] * 600 >= 415
    assert not key_mask(out).any()  # no strip of key color left
