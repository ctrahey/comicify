"""Phase 3: layout-first lettering (no network)."""

from __future__ import annotations

import hashlib
import io
from types import SimpleNamespace

from PIL import Image

from comicify import yamlio
from comicify.imaging import Imaging
from comicify.lettering.dialogue import derive_dialogue
from comicify.lettering.layout import (
    GUTTER, PanelSpeech, Rect, chains, edge_dist, order_ok, place, planned_overlap, spill,
)
from comicify.lettering.postart import (
    FACE_COVER_MAX, aim_tails, clear_sfx, covered_faces, face_cover, far_from_plan, nudge,
    register,
)
from comicify.lettering.search import MOVES, framing, solve
from comicify.llm import LLM, LLMConfig
from comicify.models import Comic, Props, ShotList
from comicify.models.lettering import Letter, PanelCheck, PanelLayout, PlannedFace
from comicify.models.scenery import Prop
from comicify.pipeline.blocking import lettered_image
from comicify.pipeline.core import Context, run_stages
from comicify.pipeline.look import FontsStage, PANEL_STAGES
from comicify.pipeline.direction import LookStage
from comicify.pipeline.vision import CharacterCheck, Check, Region, Regions, problems
from comicify.prompting import render as render_prompt
from comicify.store import Store

from test_generative import FakeImageModel, FakeVision, _copy


def _panel(pid, chars, text, beat="b1", shot="medium", props=()):
    return {"id": pid, "beat": beat, "shot": shot, "set": "s", "description": "d",
            "characters": [{"character": c, "pose": "standing", "expression": "neutral",
                            "placement": {"x": x, "y": .9}, **extra}
                           for c, x, extra in chars],
            "props": list(props),
            "text": [{"kind": k, "text": t, "speaker": s, "order": i, **({"via": v} if v else {})}
                     for i, (k, t, s, v) in enumerate(text)]}


def _shotlist(*panels) -> ShotList:
    return ShotList.model_validate({"panels": list(panels)})


def _comic(*pids) -> Comic:
    return Comic.model_validate({"pages": [{"id": "page-1", "rows": 1, "cols": len(pids),
                                            "slots": [{"panel": p, "row": 0, "col": i}
                                                      for i, p in enumerate(pids)]}]})


STORY = SimpleNamespace(beats=[SimpleNamespace(id="b1", scene="park"),
                               SimpleNamespace(id="b2", scene="office")])
PROPS = Props(props=[Prop(id="earpiece", name="Earpiece", description="a bluetooth earpiece",
                          device="earpiece"),
                     Prop(id="watch", name="Watch", description="a watch", device="watch")])


# --- the dialogue model ------------------------------------------------------------------


def test_dialogue_sides_links_turns_and_sources():
    sl = _shotlist(
        _panel("p1", [("boss", .3, {}), ("trainee", .7, {})],
               [("speech", "One.", "boss", None), ("speech", "Two.", "trainee", None),
                ("speech", "Three.", "boss", None), ("sfx", "DING", None, None)]),
        _panel("p2", [("boss", .5, {})],
               [("speech", "Hey Aria.", "boss", None), ("speech", "Hi!", "aria", "earpiece")],
               props=[{"prop": "earpiece", "held_by": "boss"}]),
        _panel("p3", [("trainee", .2, {"visible": "partial"})],
               [("speech", "Mine.", "trainee", None), ("speech", "Out here.", "visitor", None)],
               beat="b2"))
    d = derive_dialogue(sl, STORY, _comic("p1", "p2", "p3"), PROPS)
    assert [c.id for c in d.conversations] == ["conv-park", "conv-office"]
    park = d.conversations[0]
    sides = {p.id: p.side for p in park.participants}
    assert sides["boss"] == "left" and sides["trainee"] == "right"
    aria = park.participant("aria")
    assert (aria.voice, aria.via, aria.worn_by, aria.side) == ("device", "earpiece", "boss", "right")
    u = {x.text: x for x in d.utterances}
    assert u["One."].links_to == u["Three."].id  # A–B–A: linked around the reply
    assert u["Two."].links_to is None
    assert [t.speaker for t in d.turns][:4] == ["boss", "trainee", "boss", "aria"]
    assert u["Three."].turn == u["Hey Aria."].turn  # a turn crosses panels
    assert u["Hi!"].source == "device"
    assert u["Mine."].source == "on-panel"  # partial is still on panel
    assert u["Out here."].source == "off-panel"  # not in the panel at all
    assert "DING" not in u


def test_dialogue_device_prop_speaks_opposite_its_holder():
    sl = _shotlist(_panel("p1", [("hare", .3, {})], [("device", "Ping", "watch", None)],
                          props=[{"prop": "watch", "held_by": "hare"}]))
    d = derive_dialogue(sl, STORY, _comic("p1"), PROPS)
    w = d.conversations[0].participant("watch")
    assert (w.voice, w.worn_by, w.side) == ("device", "hare", "right")


# --- the letterer --------------------------------------------------------------------------


def _speech(texts, chars=(("boss", .3), ("trainee", .7)), shot="medium", via=None):
    sl = _shotlist(_panel("p1", [(c, x, {}) for c, x in chars],
                          [("speech", t, s, None) for s, t in texts], shot=shot))
    d = derive_dialogue(sl, STORY, _comic("p1"), PROPS)
    return PanelSpeech(sl.panels[0], d.for_panel("p1"), d.conversation_of("p1"), {})


def _boxes_overlap(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def test_letterer_no_overlaps_reading_order_one_tail_per_chain():
    sp = _speech([("boss", "We water the plants every single week."),
                  ("trainee", "Every week?"), ("boss", "Every single week, yes.")])
    rect = Rect(900, 500)
    heads = {"boss": (270, 380), "trainee": (630, 380)}
    letters = place(sp, rect, [], heads, {})
    balloons = [L for L in letters if L.kind == "balloon"]
    assert len(balloons) == 3
    for i, a in enumerate(balloons):
        for b in balloons[i + 1:]:
            assert not _boxes_overlap(a.box, b.box)
    assert order_ok(letters)
    assert spill(letters, rect) == 0
    for c in chains(letters):
        assert sum(1 for L in c if L.tail_to) == 1
    assert balloons[0].side == "left" and balloons[1].side == "right"


def test_tails_stop_before_faces_they_would_cross():
    sp = _speech([("trainee", "Over here!")])
    rect = Rect(900, 500)
    L = Letter(id=sp.utterances[0].id, kind="balloon", text_index=0, text="Over here!",
               speaker="trainee", side="left", source="on-panel", box=[40, 40, 260, 140])
    boss_face = (300, 180, 400, 280)  # between the balloon and the trainee
    out = aim_tails([L], sp, rect, {"boss": boss_face, "trainee": (600, 380, 700, 480)})
    tip = out[0].tail_to
    shr = (315, 195, 385, 265)
    assert not (shr[0] <= tip[0] <= shr[2] and shr[1] <= tip[1] <= shr[3])
    assert tip[0] <= 315  # stopped short, on the balloon's side


def test_a_tail_tip_never_hides_under_its_own_balloon():
    sp = _speech([("boss", "Behold!")])
    L = Letter(id=sp.utterances[0].id, kind="balloon", text_index=0, text="Behold!",
               speaker="boss", side="left", source="on-panel", box=[60, 40, 400, 240])
    out = aim_tails([L], sp, Rect(450, 450), {"boss": (20, 120, 90, 200)})  # under the edge
    cx, cy = 230, 140
    tx, ty = out[0].tail_to
    assert ((tx - cx) / 176) ** 2 + ((ty - cy) / 106) ** 2 > 1


# --- the layout search ---------------------------------------------------------------------


def test_search_frames_faces_and_clears_them():
    sp = _speech([("boss", "Let's look at the numbers together today."), ("trainee", "Sure!")])
    rect = Rect(800, 450)

    def project(mv):  # heads rise to the top of the frame unless the camera moves
        y = .22 + mv.rise * 1.2 + (mv.pull - 1) * .1
        return ({"boss": (.3 - mv.shift, y, .06 / mv.pull), "trainee": (.7 - mv.shift, y,
                                                                       .06 / mv.pull)}, {})

    s = solve(sp, rect, project)
    assert s.hit == 0
    assert framing(s.faces, rect, {"boss", "trainee"}) == 0
    assert planned_overlap(s.letters, s.faces) == 0
    assert s.move != MOVES[0]  # the plain camera put the faces under the balloons
    assert order_ok(s.letters)


def test_search_falls_back_to_speakers_when_everyone_cannot_fit():
    sp = _speech([("boss", "Hello.")], chars=(("boss", .3), ("dog", .7)))
    rect = Rect(800, 450)

    def project(mv):  # the dog's head is always below the frame
        return {"boss": (.3, .6, .06), "dog": (.7, 1.3, .05)}, {}

    s = solve(sp, rect, project)
    assert s.framed == "speakers" and s.hit == 0


def test_inserts_are_exempt_from_framing():
    sp = _speech([("trainee", "This one.")], chars=(("trainee", .1),), shot="insert")
    s = solve(sp, Rect(800, 450), lambda mv: ({"trainee": (-.2, 1.2, .05)}, {}))
    assert s.framed == "exempt" and s.move == MOVES[0]


# --- the geometric face test ---------------------------------------------------------------


def _balloon(box, **kw):
    return Letter(id="u1", kind="balloon", text_index=0, text="Hi", speaker="boss",
                  side="left", box=list(box), **kw)


def test_face_cover_thresholds():
    rect = Rect(800, 450)
    face = (400, 200, 500, 300)  # shrunk 15%: 415..485 × 215..285
    clear = face_cover([_balloon((50, 30, 300, 150))], {"boss": face}, rect)
    assert clear["boss"] == 0
    graze = face_cover([_balloon((200, 150, 420, 260))], {"boss": face}, rect)
    assert 0 < graze["boss"] <= FACE_COVER_MAX
    covered = face_cover([_balloon((380, 180, 560, 320))], {"boss": face}, rect)
    assert covered["boss"] > .5 and covered_faces(covered) == ["boss"]
    out = face_cover([_balloon((50, 30, 300, 150))], {"boss": (-200, -200, -100, -100)}, rect)
    assert out["boss"] is None  # out of frame: vision decides
    v = Check(characters=[CharacterCheck(who="boss", count=1, face_hidden_by_lettering=True)],
              other_people=0, ghost_balloons=False, stray_lettering=False, notes="")
    assert problems(v, ["boss"], clear) == []  # geometry overrides vision where it can
    assert problems(v, ["boss"], {"boss": None}) == ["boss face covered (vision)"]


def test_consistent_detections():
    from comicify.lettering.postart import consistent
    r = Rect(800, 450)
    assert consistent((100, 100, 160, 160), (110, 104, 170, 164), r)
    assert not consistent((100, 100, 160, 160), (600, 100, 660, 160), r)


def test_far_from_plan():
    plan = [PlannedFace(who="boss", cx=300, cy=200, r=40)]
    assert far_from_plan({"boss": (280, 180, 340, 240)}, plan, Rect(800, 450)) == []
    assert far_from_plan({"boss": (680, 180, 740, 240)}, plan, Rect(800, 450)) == ["boss"]


# --- post-art re-placement and SFX ---------------------------------------------------------


def test_nudge_moves_the_balloon_off_a_drawn_face_keeping_order():
    rect = Rect(800, 450)
    letters = [_balloon((100, 30, 300, 150)),
               Letter(id="u2", kind="balloon", text_index=1, text="Yo", speaker="trainee",
                      side="right", box=[500, 120, 760, 230])]
    face = (240, 90, 340, 190)  # the art drew the boss's head under the first balloon
    assert covered_faces(face_cover(letters, {"boss": face}, rect)) == ["boss"]
    moved, how = nudge(letters, {"boss": face}, [], rect)
    assert how["ids"] == ["u1"]
    assert not covered_faces(face_cover(moved, {"boss": face}, rect))
    assert order_ok(moved)
    b = moved[0].box
    assert b[0] >= GUTTER and b[1] >= GUTTER
    assert abs(how["dx"]) <= .15 * rect.w and abs(how["dy"]) <= .15 * rect.h


def test_nudge_gives_up_when_pinned():
    rect = Rect(400, 300)
    letters = [_balloon((24, 24, 376, 200))]  # fills the panel's top
    assert nudge(letters, {"boss": (150, 60, 250, 160)}, [], rect) is None


def test_clear_sfx_moves_off_screens():
    from comicify.lettering.layout import sfx_box
    rect = Rect(800, 450)
    L = Letter(id="t0", kind="sfx", text_index=0, text="BZZT", delivery="sfx",
               box=sfx_box("BZZT", 400, 200, 60), size_px=60)
    screen = (330, 150, 470, 260)
    moved = clear_sfx(L, rect, [("screen", screen)], [])
    assert moved.moved and moved.moved["why"] == ["screen"]
    assert edge_dist(screen, ((moved.box[0] + moved.box[2]) / 2, moved.box[1])) > 0
    assert clear_sfx(moved, rect, [("screen", screen)], []) is moved


def test_register_finds_the_layout_crop():
    layout = Image.new("RGB", (400, 200), "gray")
    layout.paste((255, 255, 255), (40, 30, 160, 90))
    art = Image.new("RGB", (440, 220), "gray")
    art.paste((255, 255, 255), (64, 43, 196, 109))  # the same at ×1.1, shifted by 20/10 px
    win, score = register(layout, art, 2.0)
    assert score > .7
    k = 400 / (win[2] - win[0])  # the art's block, mapped through the window, lands on ours
    assert abs((64 - win[0]) * k - 40) < 10 and abs((196 - win[0]) * k - 160) < 10


def test_lettered_input_draws_letters_smaller():
    lay = PanelLayout(panel="p", version=1, width=512, height=256, shot="medium",
                      letters=[_balloon((100, 50, 300, 150), lines=["HI"])])
    im = lettered_image(Image.new("L", (448, 224), 128), lay)
    assert im.size == (1024, 512)
    px = im.load()
    assert px[300, 200] == (255, 255, 255)  # inside the balloon
    assert px[205, 200] != (255, 255, 255)  # the edge at 100% is outside the 88% balloon


# --- the render loop: retry and flag -------------------------------------------------------

ONE = frozenset({"wake-me-command"})


def _fail(cast):
    return Check(characters=[CharacterCheck(who=c, count=2, face_hidden_by_lettering=False)
                             for c in cast], other_people=0, ghost_balloons=False,
                 stray_lettering=False, notes="duplicate")


def _pass(cast):
    return Check(characters=[CharacterCheck(who=c, count=1, face_hidden_by_lettering=False)
                             for c in cast], other_people=0, ghost_balloons=False,
                 stray_lettering=False, notes="")


def _render(project, model, vision):
    ctx = Context(project, only=ONE, imaging=Imaging(project, model), vision=vision)
    run_stages(ctx, [LookStage(), FontsStage(), *PANEL_STAGES])
    return yamlio.read_model(Store(project, "ink-flat").panel_check_path("wake-me-command"),
                             PanelCheck)


def test_retry_until_a_render_passes(tmp_path):
    project = _copy(tmp_path)
    model, vision = FakeImageModel(), FakeVision([_fail(["hare"]), _pass(["hare"])])
    chk = _render(project, model, vision)
    assert chk.status == "pass" and chk.chosen == 2 and len(chk.attempts) == 2
    assert chk.attempts[0].problems == ["hare ×2"]
    renders = [a for c, a, _ in model.calls if c == "seedream-5-flash-edit"
               and a["prompt"].startswith("Image 1")]
    assert len(renders) == 2  # attempt 2 is a new sample (salted cache key), same request
    st = Store(project, "ink-flat")
    assert st.panel_take_path("wake-me-command", 2).with_suffix(".jpg").exists()
    raw = st.panel_take_path("wake-me-command", 2, raw=True).with_suffix(".jpg")
    assert raw.exists() and raw.read_bytes() != \
        st.panel_take_path("wake-me-command", 2).with_suffix(".jpg").read_bytes()
    assert chk.art.endswith("wake-me-command-2.jpg")


def test_three_failures_flag_the_panel_with_a_note(tmp_path):
    project = _copy(tmp_path)
    model, vision = FakeImageModel(), FakeVision([_fail(["hare"])] * 3)
    chk = _render(project, model, vision)
    assert chk.status == "flagged" and len(chk.attempts) == 3
    assert chk.note and "hare ×2" in chk.note
    assert Store(project, "ink-flat").panel_raster_path("wake-me-command").exists()


def test_a_refused_render_is_retried(tmp_path):
    project = _copy(tmp_path)

    class Refusing(FakeImageModel):
        def run(self, spec, args, images):
            if args["prompt"].startswith("Image 1") and not getattr(self, "refused", False):
                self.refused = True
                raise RuntimeError("content_policy_violation")
            return super().run(spec, args, images)

    chk = _render(project, Refusing(), FakeVision())
    # a refusal (not billed) is asked again within the attempt; it doesn't use up a take
    assert chk.status == "pass" and chk.chosen == 1 and len(chk.attempts) == 1
    assert not chk.attempts[0].error
    assert any("refused" in n for n in chk.attempts[0].notes)


def test_a_render_refused_every_time_fails_the_attempt(tmp_path):
    project = _copy(tmp_path)

    class AlwaysRefusing(FakeImageModel):
        def run(self, spec, args, images):
            if args["prompt"].startswith("Image 1"):
                self.refusals = getattr(self, "refusals", 0) + 1
                if self.refusals <= 3:  # the first attempt and both of its re-asks
                    raise RuntimeError("content_policy_violation")
            return super().run(spec, args, images)

    chk = _render(project, AlwaysRefusing(), FakeVision())
    assert chk.chosen == 2 and "content_policy" in (chk.attempts[0].error or "")


# --- vision calls go through the LLM layer, cached by image content -----------------------


def test_vision_calls_are_cached_by_image_content(tmp_path, monkeypatch):
    project = _copy(tmp_path)
    calls = []

    class FakeAgent:
        def __init__(self, model, output_type, **kw):
            self.output_type = output_type

        def run_sync(self, parts):
            calls.append(hashlib.sha256(parts[1].data).hexdigest())
            return SimpleNamespace(output=Regions(regions=[Region(
                kind="face", who="hare", x_min=.1, y_min=.1, x_max=.2, y_max=.2)]),
                usage=SimpleNamespace(requests=1, input_tokens=100, output_tokens=10))

    monkeypatch.setattr("comicify.llm.Agent", FakeAgent)
    llm = LLM(project, LLMConfig(default_model="fake:vision"))
    prompt = render_prompt("vision-faces", cast=[], devices=[], second_look=[])

    def png(color):
        buf = io.BytesIO()
        Image.new("RGB", (8, 8), color).save(buf, format="PNG")
        return buf.getvalue()

    a = llm.vision(prompt, [(png("red"), "image/png")], Regions)
    b = llm.vision(prompt, [(png("red"), "image/png")], Regions)  # same bytes: cached
    c = llm.vision(prompt, [(png("blue"), "image/png")], Regions)  # new content: a call
    assert len(calls) == 2 and not a.cached and b.cached and not c.cached
    assert b.output == a.output
    from comicify.usage import ledger
    stages = [e.stage for e in ledger(project)]
    assert stages.count("vision-faces") == 3



def test_verify_matches_a_cast_id_echoed_with_other_casing():
    """Vision may answer 'Ada' for the cast id `ada`: that is the character, not a miss."""
    from comicify.pipeline.vision import CharacterCheck, Check, problems
    c = Check(characters=[CharacterCheck(who="Ada", count=1, face_hidden_by_lettering=False)],
              other_people=0, ghost_balloons=False, stray_lettering=False, misattributed=[], notes="")
    assert problems(c, ["ada"], {}) == []
    c.characters[0].count = 0
    assert problems(c, ["ada"], {}) == ["ada missing"]
