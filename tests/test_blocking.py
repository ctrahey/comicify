"""Phase 6: blocking quality — body types, quadruped poses, set furniture, camera rules.

No network: everything here is code-only blocking (plans and ray-marched clay).
"""

from __future__ import annotations

import math
import typing
from pathlib import Path

import numpy as np
import pytest

from comicify.blocking import (blocked_pose, library, plan_panel, png_bytes, portrait,
                               render_blocking, render_portrait, scene_for)
from comicify.blocking.bodies import QUADRUPED_POSES, Build, build_for, quadruped_pose
from comicify.blocking import furniture as fur
from comicify.blocking.plan import camera_of, reshape, shoulder_of
from comicify.compiler import panel_prompt
from comicify.lettering.layout import PanelSpeech, Rect
from comicify.lettering.search import solve
from comicify.models.composition import FigurePlacement, PanelComposition
from comicify.models.scenery import Furniture, Set
from comicify.models.shotlist import CharacterInPanel, Panel, Placement, PropInPanel
from comicify.project import Project
from comicify.store import Store

FIXTURE = Path(__file__).parent / "fixtures" / "tortoise-hare"


@pytest.fixture(scope="module")
def store() -> Store:
    return Store(Project.locate(FIXTURE))


@pytest.fixture(scope="module")
def chars(store):
    return {c: store.character(c) for c in store.character_ids()}


def _panel(shot="medium", angle="eye-level", cast=(("hare", "standing", "standing", .4),),
           description="A panel.", props=(), set_="meadow-course", facing="right", plane=None):
    chars_ = [CharacterInPanel(character=c, pose=pose, expression="calm", stance=stance,
                               facing=facing, placement=Placement(x=x, y=.9),
                               **({"plane": plane[i]} if plane else {}))
              for i, (c, pose, stance, x) in enumerate(cast)]
    p = Panel(id="t", beat="b", shot=shot, angle=angle, set=set_, description=description,
              characters=chars_, props=list(props))
    comp = PanelComposition(panel="t", aspect=1.5, figures=[
        FigurePlacement(character=c.character, x=c.placement.x, ground=.9, stance=c.stance,
                        plane=c.plane, facing=c.facing) for c in chars_])
    return p, comp


# --- body types ---------------------------------------------------------------------------


def test_builds_come_from_the_visual_description(chars):
    hare = build_for(chars["hare"], "biped")
    assert hare is not None and hare.ears > .2 and abs(hare.head - 1 / 3.5) < .01
    assert "long ears" in hare.kind
    tortoise = build_for(chars["tortoise"], "quadruped")
    assert tortoise is not None and tortoise.shell
    person = chars["hare"].model_copy(deep=True)
    person.visual = person.visual.model_copy(update={
        "species": "human", "silhouette": "an office worker in a suit",
        "proportions": "average adult proportions"})
    assert build_for(person, "biped") is None  # the default mannequin, unchanged
    child = person.model_copy(deep=True)
    child.visual = child.visual.model_copy(update={"silhouette": "a small child"})
    assert build_for(child, "biped").head == pytest.approx(.2)
    stocky = person.model_copy(deep=True)
    stocky.visual = stocky.visual.model_copy(update={"silhouette": "a stocky, broad bulldozer "
                                                                   "driver"})
    b = build_for(stocky, "biped")
    assert b.girth > 1.2 and b.width > 1.1
    # "2 heads tall" is a head size, not a tall build
    group = chars["onlookers"]
    assert "tall" not in (build_for(group, "group").kind if build_for(group, "group") else "")


def test_a_default_build_leaves_the_pose_exactly_as_it_was():
    joints = library()["running"].joints
    same = reshape(joints, Build(kind="x"))
    for k, v in joints.items():
        assert np.allclose(same[k], v)


def test_a_big_head_build_keeps_the_figure_its_height(chars):
    b = build_for(chars["hare"], "biped")
    j = reshape(library()["standing"].joints, b)
    top = j["head"][1] + b.head / 2
    assert .95 < top < 1.05
    assert j["neck"][1] < library()["standing"].joints["neck"][1]


# --- quadruped poses -------------------------------------------------------------------------


def test_quadrupeds_walk_run_sit_lie_and_wave():
    assert quadruped_pose("walking", "standing") == "quadruped-walking"
    assert quadruped_pose("running", "standing") == "quadruped-running"
    assert quadruped_pose("sitting-phone", "sitting") == "quadruped-sitting"
    assert quadruped_pose("lying", "lying") == "quadruped-lying"
    assert quadruped_pose("cheering", "standing") == "quadruped-waving"
    assert quadruped_pose("standing", "standing") == "quadruped"
    assert set(_QUAD_VALUES()) <= set(QUADRUPED_POSES)


def _QUAD_VALUES():
    from comicify.blocking.bodies import _QUAD
    return _QUAD.values()


def test_the_tortoise_dossier_strip_shows_distinct_poses(chars):
    tortoise = chars["tortoise"]
    seen = {}
    for slug, stance in (("plodding", "standing"), ("sprinting", "standing"),
                         ("napping", "lying"), ("sitting", "sitting"),
                         ("waving-to-onlookers", "standing"), ("standing", "standing")):
        body, pose = blocked_pose(tortoise, slug, stance)
        assert body == "quadruped"
        clay = png_bytes(render_portrait(portrait(tortoise, slug, stance, width=120,
                                                  height=140)).clay)
        seen[pose] = clay
    assert len(seen) == 6  # six poses, six different mannequins
    assert len(set(seen.values())) == 6


def test_a_dog_without_a_build_keeps_phase_1_geometry(chars):
    dog = chars["tortoise"].model_copy(deep=True)
    dog.visual = dog.visual.model_copy(update={"species": "dog", "silhouette": "a dog",
                                               "proportions": "four legs"})
    assert build_for(dog, "quadruped") is None
    b = portrait(dog, "standing", "standing")
    assert b.figures[0].pose == "quadruped" and b.figures[0].build is None


# --- set furniture ------------------------------------------------------------------------


def test_furniture_kinds_match_the_schema():
    kinds = typing.get_args(Furniture.model_fields["kind"].annotation)
    assert set(kinds) == set(fur.KINDS)


def test_a_set_without_furniture_still_loads_and_reads_its_landmarks(store):
    s = store.set("meadow-course")
    assert s.furniture == []
    back = fur.pick(s, "backrest")
    assert back.kind == "tree" and "oak" in back.name
    assert fur.pick(s, "surface") is None


def test_explicit_furniture_wins_over_landmarks(store):
    s = store.set("meadow-course").model_copy(update={"furniture": [
        Furniture(name="a mossy boulder", kind="rock")]})
    assert fur.pick(s, "backrest").name == "a mossy boulder"
    assert fur.pick(s, "seat").name == "a mossy boulder"


def test_reclining_against_the_napping_tree_stages_a_trunk(store, chars):
    p, comp = _panel(cast=(("hare", "lounging-under-tree", "sitting", .5),))
    b = plan_panel(p, comp, chars, set_=store.set("meadow-course"))
    (box,) = b.boxes
    assert box.role == "backrest" and box.shape == "trunk" and "oak" in box.name
    # the generic box is kept with no set to read
    b2 = plan_panel(p, comp, chars)
    assert b2.boxes[0].shape is None and b2.boxes[0].name is None
    # and the prompt names the tree
    compiled = panel_prompt(p, characters=chars, art=_art(), set_=store.set("meadow-course"),
        props={},
        comp=comp, groups=set(), ref_index={"hare": 2},
        placeholders=[(bx.role, bx.name) for bx in b.boxes])
    assert "oak" in compiled.prompt


def _art():
    from comicify.direction import available, load_pack
    from comicify.models.direction import Axis
    return load_pack(available()[Axis.ART]["ink-flat"])


def test_a_desk_and_a_car_come_from_the_set(chars):
    office = Set(id="office", name="The Office", description="An office.", mood="busy",
                 landmarks=["the reception counter", "Sam's corner desk"])
    p, comp = _panel(cast=(("hare", "typing-at-desk", "sitting", .5),), set_="office")
    b = plan_panel(p, comp, chars, set_=office)
    roles = {bx.role: bx for bx in b.boxes}
    assert roles["surface"].name == "Sam's corner desk" and roles["seat"].name is None
    cab = Set(id="cab", name="The Cab", description="Inside a taxi.", mood="rainy",
              landmarks=["the yellow taxi"])
    p, comp = _panel(cast=(("hare", "sitting", "sitting", .5),), set_="cab")
    b = plan_panel(p, comp, chars, set_=cab)
    assert {bx.role for bx in b.boxes} == {"seat", "vehicle"}
    render_blocking(b)  # rotated boxes render


# --- camera rules -------------------------------------------------------------------------


def _aim_error(b, part="l_wri"):
    _, parts = scene_for(b, with_parts=True)
    cam = camera_of(b)
    u, v, _ = cam.project(parts["hare"][part], b.aspect)
    return math.hypot(u - .5, v - .5)


def test_an_extreme_close_up_of_a_hand_frames_the_hand(chars):
    p, comp = _panel(shot="extreme-close-up", description="The Hare's paw taps the watch.",
                     cast=(("hare", "talking-into-watch", "standing", .5),),
                     props=[PropInPanel(prop="racer-pacer", held_by="hare")])
    b = plan_panel(p, comp, chars)
    assert _aim_error(b, "l_wri") < .05
    p2, comp2 = _panel(shot="extreme-close-up", description="The Hare's eyes snap open.",
                       cast=(("hare", "standing", "standing", .5),))
    b2 = plan_panel(p2, comp2, chars)
    assert _aim_error(b2, "head") < .15  # the face, not the hands


def test_over_the_shoulder_puts_the_shoulder_at_an_edge_back_to_camera(chars):
    p, comp = _panel(shot="over-the-shoulder",
                     cast=(("tortoise", "standing", "standing", .6),
                           ("hare", "standing", "standing", .4)))
    assert shoulder_of(p) == "hare"
    b = plan_panel(p, comp, chars)
    hare, tortoise = b.figure("hare"), b.figure("tortoise")
    assert hare.shoulder and not tortoise.shoulder
    assert hare.origin[2] > tortoise.origin[2] + .5  # nearer the camera
    assert math.sin(hare.yaw) < -.5  # facing away from the camera (−Z)
    assert hare.head.x < .3 or hare.head.x > .7  # at a frame edge
    assert .1 < tortoise.head.x < .9 and 0 < tortoise.head.y < 1
    # the search doesn't need the shoulder's face framed
    rect = Rect(600, 400)
    sp = PanelSpeech(p, [], None, {})
    s = solve(sp, rect, lambda mv: ({"hare": (-.2, .5, .1), "tortoise": (.6, .5, .05)}, {}),
              exempt=frozenset({"hare"}))
    assert s.framed == "all"


def test_over_the_shoulder_alone_looks_at_the_hands(chars):
    p, comp = _panel(shot="over-the-shoulder", cast=(("hare", "checking-watch", "standing",
                                                        .5),))
    b = plan_panel(p, comp, chars)
    hare = b.figure("hare")
    assert hare.shoulder
    # the hands in frame, the head at a side edge (not the back filling the frame)
    assert .2 <= hare.hand.x <= .8 and .2 <= hare.hand.y <= .8
    assert min(hare.head.x, 1 - hare.head.x) <= .23


def test_high_and_low_angles_look_down_and_up(chars):
    for angle in ("high", "low"):
        for shot in ("establishing", "wide", "medium"):
            p, comp = _panel(shot=shot, angle=angle,
                             cast=(("tortoise", "standing", "standing", .5),))
            b = plan_panel(p, comp, chars)
            pos, tgt = np.array(b.camera.pos), np.array(b.camera.target)
            run = math.hypot(*(pos - tgt)[[0, 2]])
            pitch = math.degrees(math.atan2(pos[1] - tgt[1], run))
            if angle == "high":
                assert pitch >= 19.9, (shot, pitch)
            else:
                assert pitch <= -7.9 and pos[1] > 0, (shot, pitch, pos)


# --- determinism --------------------------------------------------------------------------


def test_phase_6_blocking_is_byte_reproducible(store, chars):
    p, comp = _panel(cast=(("hare", "lounging-under-tree", "sitting", .35),
                           ("tortoise", "plodding", "standing", .7)))
    a = plan_panel(p, comp, chars, set_=store.set("meadow-course"))
    b = plan_panel(p, comp, chars, set_=store.set("meadow-course"))
    assert a.model_dump() == b.model_dump()
    assert png_bytes(render_blocking(a).clay) == png_bytes(render_blocking(b).clay)


def test_search_keeps_the_main_character_framed_when_everyone_cannot_be(chars):
    # p8 live run: a big foreground head no move could frame with the rest fell out of the
    # panel when only speakers (none) had to stay in frame.
    p, comp = _panel(cast=(("hare", "standing", "standing", .2),
                           ("tortoise", "standing", "standing", .7)))
    sp = PanelSpeech(p, [], None, {})

    def project(mv):  # the tortoise is always below the frame; the hare fits only pulled back
        hx = .5 if mv.pull >= 1.3 else -.3
        return {"hare": (hx, .5, .08), "tortoise": (.7, 1.4, .03)}, {}

    s = solve(sp, Rect(600, 400), project)
    assert s.framed == "main" and s.move.pull >= 1.3


def test_an_upright_tail_does_not_stand_a_dog_on_two_legs(chars):
    """'upright' about a part (tail, ears) is not an upright body; trotting is walking."""
    from comicify.blocking.plan import body_plan
    tortoise = chars["tortoise"]
    dog = tortoise.model_copy(deep=True)
    dog.visual.species = "dog (medium mixed-breed)"
    dog.visual.silhouette = "Medium four-legged dog trotting, with an upright wagging tail."
    dog.visual.proportions = "Short sturdy legs, floppy ears."
    assert body_plan(dog, False) == "quadruped"
    assert blocked_pose(dog, "trotting-on-leash", "standing") == ("quadruped",
                                                                  "quadruped-walking")
    meerkat = dog.model_copy(deep=True)
    meerkat.visual.species = "meerkat"
    meerkat.visual.silhouette = "Stands upright on its hind legs, very upright ears."
    assert body_plan(meerkat, False) == "biped"
