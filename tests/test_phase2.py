"""Phase 2: every frame drawn (spend cap, re-rolls and takes, compiler data, polish). No network."""

from __future__ import annotations

import math

import pytest
from PIL import Image, ImageDraw

from comicify import budget, yamlio
from comicify.blocking import library, plan_panel, resolve
from comicify.budget import RunConfig, SpendCapReached, run_spend
from comicify.compiler import (
    background_phrase, expression_phrase, placeholder_name, stated_group_size,
)
from comicify.imaging import Imaging
from comicify.lettering.layout import PanelSpeech, Rect, center, sfx_box, tail_geometry
from comicify.lettering.postart import (
    aim_tails, clear_sfx, face_aim, fit_window, inset_frame, tail_boxes,
)
from comicify.manifest import Manifest
from comicify.models import Set
from comicify.models.lettering import Letter, PanelCheck
from comicify.models.shotlist import Shot
from comicify.pipeline.blocking import composition
from comicify.pipeline.core import Action, Context, StageFailed, decide, run_stages
from comicify.pipeline.direction import LookStage
from comicify.pipeline.generative import PanelRenderStage, choose_take
from comicify.pipeline.look import FontsStage, PANEL_FAILURES_OK, PANEL_STAGES
from comicify.stages.editorial import expression_runs
from comicify.store import Store
from comicify.usage import Usage

from test_generative import FakeImageModel, FakeVision, _copy

PID = "wake-me-command"
ONE = frozenset({PID})


def _ctx(project, model, force=frozenset(), vision=None):
    return Context(project, force=force, only=ONE, imaging=Imaging(project, model),
                   vision=vision or FakeVision())


def _run(project, model, force=frozenset(), vision=None):
    return run_stages(_ctx(project, model, force, vision),
                      [LookStage(), FontsStage(), *PANEL_STAGES], tolerate=PANEL_FAILURES_OK)


def _check(project) -> PanelCheck:
    return yamlio.read_model(Store(project, "ink-flat").panel_check_path(PID), PanelCheck)


def _renders(model):
    return [a for c, a, _ in model.calls if a.get("prompt", "").startswith("Image 1")]


# --- re-roll: a new take, every take kept, the chosen one in the manifest -----------------


def test_force_one_panel_rerolls_it_and_keeps_every_take(tmp_path):
    project = _copy(tmp_path)
    model = FakeImageModel()
    _run(project, model)
    first = _check(project)
    assert (first.roll, first.chosen) == (0, 1)
    n0 = len(_renders(model))

    _run(project, model)  # unchanged: nothing re-runs, nothing is paid for
    assert len(_renders(model)) == n0

    _run(project, model, force=frozenset({f"panel-render:{PID}"}))
    chk = _check(project)
    assert chk.roll == 1 and chk.chosen == 4  # roll 1's takes are 4..6
    assert [a.n for a in chk.earlier] == [1] and chk.earlier[0].clean == first.art
    assert len(_renders(model)) == n0 + 1  # a new sample (new salt), not a cache replay
    st = Store(project, "ink-flat")
    for n in (1, 4):
        take = st.panel_take_path(PID, n).with_suffix(".jpg")
        assert take.exists() and take.with_name(take.stem + ".provenance.yaml").exists()
    m = Manifest.load(project)
    assert m.entries[project.rel(st.panel_check_path(PID))].take == chk.art

    # pick the earlier take back: free, and the check stays fresh (not pinned)
    calls = len(model.calls)
    back = choose_take(Context(project, look="ink-flat", only=ONE), PID, 1)
    assert back.chosen == 1 and back.art == first.art and back.picked
    m = Manifest.load(project)
    assert m.entries[project.rel(st.panel_check_path(PID))].take == first.art
    ctx = _ctx(project, model)
    job = next(j for j in PanelRenderStage().jobs(ctx) if j.key == f"panel-render:{PID}")
    assert decide(ctx, m, job).action == Action.FRESH
    _run(project, model)  # re-crops the picked take; no paid call
    assert len(model.calls) == calls


def test_force_by_job_key_only_forces_that_job(tmp_path):
    project = _copy(tmp_path)
    ctx = Context(project, force=frozenset({"panel-render:p9"}))
    assert ctx.forced("panel-render", "panel-render:p9")
    assert not ctx.forced("panel-render", "panel-render:p1")
    assert Context(project, force=frozenset({"panel-render"})).forced("panel-render", "x:y")


# --- the spend cap ------------------------------------------------------------------------


def test_spend_cap_stops_new_paid_calls_and_cache_hits_stay_free(tmp_path):
    project = _copy(tmp_path)
    model = FakeImageModel()
    with run_spend(0.03) as run:  # room for the sheet and one render, not the removal edit
        with pytest.raises(StageFailed) as e:
            _run(project, model)
    assert run.stopped and run.total <= 0.03 + 1e-9
    assert any(isinstance(err, SpendCapReached) for _, err in e.value.failures)
    assert not Store(project, "ink-flat").panel_check_path(PID).exists()  # retried next run
    paid = len(model.calls)

    with run_spend(None) as run:  # uncapped: picks up where it stopped
        _run(project, model)
    assert _check(project).status == "pass"
    assert len(model.calls) > paid and run.spent["images"] > 0

    with run_spend(0.0) as run:  # a zero cap: everything already paid for replays free
        _run(project, model, force=frozenset({"panel-art-crop"}))
    assert not run.stopped and run.total == 0


def test_run_spend_reserves_and_splits_by_kind():
    run = budget.RunSpend(cap=0.05)
    run.reserve(0.03)
    with pytest.raises(SpendCapReached):
        run.reserve(0.03)  # 0.03 in flight + 0.03 > 0.05
    assert run.stopped
    with pytest.raises(SpendCapReached):
        run.reserve(0.0)  # once stopped, no new paid call starts
    run.add("panel-render", "fal:bytedance/seedream", Usage(est_cost_usd=0.027, images=1))
    run.add("vision-faces", "test", Usage())
    assert run.spent["images"] == pytest.approx(0.027) and run.calls["vision"] == 1
    assert "images $0.03" in run.line() and "(reached)" in run.line()


def test_run_config_from_comicify_toml(tmp_path):
    project = _copy(tmp_path)
    (project.root / "comicify.toml").write_text(
        '[llm]\nmodel = "test"\n\n[render]\nspend_cap_usd = 1.5\nworkers = 6\n')
    cfg = RunConfig.load(project)
    assert (cfg.spend_cap_usd, cfg.workers) == (1.5, 6)


# --- content-policy refusals --------------------------------------------------------------


def test_refusals_are_not_counted_as_attempts(tmp_path):
    project = _copy(tmp_path)

    class Refusing(FakeImageModel):
        n = 0

        def run(self, spec, args, images):
            if args["prompt"].startswith("Image 1") and Refusing.n < 2:
                Refusing.n += 1
                raise RuntimeError("Error: content_policy_violation (not billed)")
            return super().run(spec, args, images)

    _run(project, Refusing())
    chk = _check(project)
    assert chk.chosen == 1 and len(chk.attempts) == 1
    assert sum("refused" in n for n in chk.attempts[0].notes) == 2


# --- compiler data ------------------------------------------------------------------------


def test_backgrounds_come_from_the_art_pack_and_name_the_set(tmp_path):
    project = _copy(tmp_path)
    art = Store(project, "ink-flat").art()
    assert "Meadow" in background_phrase(art, Shot.WIDE, "Meadow")
    assert "in full" in background_phrase(art, Shot.ESTABLISHING, "Meadow")
    assert "Meadow" not in background_phrase(art, Shot.INSERT, "Meadow")
    custom = art.model_copy(update={"generative": art.generative.model_copy(
        update={"backgrounds": {"medium": "{set} in loose pencil"}})})
    assert background_phrase(custom, Shot.CLOSE_UP, "Meadow") == "Meadow in loose pencil"


def test_placeholders_are_named_from_the_set():
    s = Set(id="nap-tree", name="The Nap Tree", description="d", mood="m",
            landmarks=["the wooden course marker post", "the big shady oak beside the path"])
    assert placeholder_name("backrest", s) == "the big shady oak beside the path"
    assert placeholder_name("seat", s) == "something to sit on"
    assert placeholder_name("backrest", None) == "something to lean against"


def test_expressions_are_spelled_out():
    assert expression_phrase("smug").startswith("smug expression (half-lidded eyes")
    assert "tiny pupils" in expression_phrase("startled-awake")
    assert expression_phrase("mildly-surprised").startswith("mildly surprised expression (brows")
    assert expression_phrase("moonstruck") == "moonstruck expression"


def test_group_size_is_read_from_the_character(tmp_path):
    project = _copy(tmp_path)
    ch = Store(project).character("onlookers")
    assert stated_group_size(ch) == (5, 5)
    v = ch.visual.model_copy(update={"species": "meadow animals",
                                     "silhouette": "a bumpy row of five to six small animal heads",
                                     "proportions": "2 heads tall"})
    assert stated_group_size(ch.model_copy(update={"visual": v})) == (5, 6)
    v = v.model_copy(update={"silhouette": "a crowd", "species": "animals: a fox, an owl and a mouse"})
    assert stated_group_size(ch.model_copy(update={"visual": v})) == (3, 3)


def test_expression_runs_are_linted(tmp_path):
    project = _copy(tmp_path)
    st = Store(project)
    panels = st.shotlist().panels
    found = expression_runs(panels)  # the fixture's tortoise is 'content' three times running
    assert [n.targets for n in found if "tortoise" in n.id] == \
        [["wrist-buzzes", "neck-and-neck", "wheres-the-x"]]
    for p in panels[:3]:
        for c in p.characters:
            if c.character == "hare":
                c.expression = "shocked" if p is panels[1] else "startled"
                c.visible = "full"
    notes = expression_runs(panels)
    hare = [n for n in notes if "hare" in n.id]
    if sum(any(c.character == "hare" for c in p.characters) for p in panels[:3]) == 3:
        assert hare and hare[0].targets == [p.id for p in panels[:3]]
    for p in panels:  # a lasting state (asleep) never counts
        for c in p.characters:
            c.expression = "sleeping"
    assert expression_runs(panels) == []


# --- tails, SFX and the model's own frame -------------------------------------------------


def test_tails_aim_at_the_face_center_and_stop_short():
    face = (800, 80, 1100, 340)  # a wide box: ears and the back of the head included
    tip, aim = face_aim(face, (190, 110))
    assert aim == (950, 80 + 260 * .62)
    assert tip[0] > 800 + 60  # well past the box's near edge (the old aim point)
    assert math.dist(tip, aim) == pytest.approx(.3 * 260, abs=1)


def test_a_long_tail_reaches_its_speaker():
    L = Letter(id="u1", kind="balloon", text_index=0, text="Hi", speaker="hare", side="left",
               box=[80, 24, 300, 190], tail_to=[900, 230], aimed=True)
    _, poly = tail_geometry(L)
    tip = max(poly, key=lambda p: p[0])
    assert tip[0] > 880  # not capped short on the body (live run, p7)


def test_sfx_moves_off_a_tail():
    rect = Rect(800, 450)
    b = Letter(id="u1", kind="balloon", text_index=0, text="Hi", speaker="crowd", side="right",
               box=[500, 24, 700, 140], tail_to=[560, 380], aimed=True)
    tails = tail_boxes([b])
    sfx = Letter(id="t0", kind="sfx", text_index=1, text="SNAP!", delivery="sfx",
                 box=sfx_box("SNAP!", 560, 260, 60), size_px=60)
    moved = clear_sfx(sfx, rect, [("tail", t) for t in tails], [b.box])
    assert moved.moved and "tail" in moved.moved["why"]
    assert moved.moved["overlap_after"] == 0


def test_inset_frame_is_found_and_the_window_kept_inside_it():
    im = Image.new("RGB", (400, 300), (250, 250, 250))
    d = ImageDraw.Draw(im)
    d.rectangle((20, 30, 379, 269), outline=(10, 10, 10), width=4)
    d.rectangle((24, 34, 375, 265), fill=(90, 140, 200))
    box = inset_frame(im)
    assert box is not None and 20 < box[0] < 30 and 30 < box[1] < 40
    assert 370 < box[2] < 380 and 260 < box[3] < 270
    win = fit_window([0, 0, 400, 300], box, 400 / 300)
    assert win[0] >= box[0] and win[1] >= box[1] and win[2] <= box[2] and win[3] <= box[3]
    assert (win[2] - win[0]) / (win[3] - win[1]) == pytest.approx(4 / 3, rel=1e-3)
    # full-bleed art, and a pale sky with no border line, are left alone
    assert inset_frame(Image.new("RGB", (400, 300), (90, 140, 200))) is None
    sky = Image.new("RGB", (400, 300), (250, 250, 250))
    ImageDraw.Draw(sky).rectangle((0, 120, 400, 300), fill=(60, 140, 60))
    assert inset_frame(sky) is None
    # dark full-bleed art is no border line, however far in the dark goes
    assert inset_frame(Image.new("RGB", (400, 300), (40, 45, 50))) is None
    night = Image.new("RGB", (400, 300), (40, 45, 50))
    ImageDraw.Draw(night).rectangle((60, 50, 340, 250), fill=(240, 240, 240))
    assert inset_frame(night) is None
    # a white margin and a border line around dark art is still a frame
    framed = Image.new("RGB", (400, 300), (250, 250, 250))
    ImageDraw.Draw(framed).rectangle((20, 30, 379, 269), fill=(30, 30, 30))
    box = inset_frame(framed)
    assert box is not None and 20 < box[0] < 40 and 30 < box[1] < 50


def test_crowd_lines_aim_at_a_drawn_member(tmp_path):
    project = _copy(tmp_path)
    sp = PanelSpeech(panel=None, utterances=[], conversation=None, device_worn={})
    rect = Rect(800, 450)
    crowd = Letter(id="u9", kind="balloon", text_index=0, text="WOW", speaker="onlookers",
                   side="right", box=[520, 24, 720, 130], tail_to=[600, 300])
    cast = {"tortoise": (450, 250, 520, 320)}
    members = [(600, 150, 640, 190), (700, 200, 740, 240), (470, 240, 510, 280)]
    out = aim_tails([crowd], sp, rect, cast, None, {"onlookers": members})
    tip = out[0].tail_to
    assert tip and math.dist(tip, center(members[0])) < 40  # the nearest member, not the plan


# --- reclining and lying poses ------------------------------------------------------------


def test_reclining_with_a_watch_keeps_the_raised_arm_off_the_face(tmp_path):
    project = _copy(tmp_path)
    assert resolve("reclining-talking-into-watch", "sitting").name == "reclining-wrist"
    assert resolve("lounging-under-tree", "standing").name == "reclining"
    st = Store(project)
    panel = next(p for p in st.shotlist().panels if p.id == PID)
    panel = panel.model_copy(deep=True)
    panel.characters[0].pose = "reclining-talking-into-watch"
    chars = {c: st.character(c) for c in st.character_ids()}
    comp = composition(Context(project)).for_panel(PID)
    for facing in ("left", "right"):
        panel.characters[0].facing = facing
        comp.figures[0].facing = facing
        b = plan_panel(panel, comp, chars)
        f = b.figures[0]
        assert f.pose == "reclining-wrist"
        assert bool(f.mirror) == (facing == "left")
        assert math.dist((f.head.x, f.head.y), (f.hand.x, f.hand.y)) > f.head_r  # not in front
    lib = library()
    for name in ("reclining", "lying"):
        j = lib[name].joints
        assert j["l_elb"][1] < j["head"][1] + .05 and j["r_elb"][1] < j["head"][1] + .05
