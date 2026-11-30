"""Phase 5: character dossiers in the appendix (no network, no paid calls)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from PIL import Image

from comicify import yamlio
from comicify.blocking import library, portrait, render_portrait, png_bytes
from comicify.models.cast import Cast, CastMember, Character, Role
from comicify.models.shotlist import TextElement, TextKind
from comicify.pipeline.core import Context, run_stages
from comicify.pipeline.direction import LookStage
from comicify.project import Project
from comicify.render.backends import FontMode
from comicify.render.dossier import dossier_pages, dossiers, pose_tile, speakers
from comicify.render.run import render
from comicify.render.scene import Asset
from comicify.store import Store

FIXTURE = Path(__file__).parent / "fixtures" / "tortoise-hare"
LOOK = "sunday-funnies"  # the fixture's chosen look; it has no art on disk


@pytest.fixture
def project(tmp_path) -> Project:
    shutil.copytree(FIXTURE, tmp_path / "comic")
    return Project.locate(tmp_path / "comic")


def _add_line(project: Project, panel: str, speaker: str, kind=TextKind.SPEECH) -> None:
    st = Store(project)
    sl = st.shotlist()
    p = next(p for p in sl.panels if p.id == panel)
    p.text.append(TextElement(kind=kind, text="Hello there!", speaker=speaker, order=9))
    yamlio.write_model(st.path(type(sl)), sl)


def _assets(page) -> list[Asset]:
    return [n for n in page.walk() if isinstance(n, Asset)]


def test_speaking_cast_members_get_dossiers_in_cast_order(project):
    st = Store(project)
    assert set(speakers(st.shotlist())) == {"hare", "tortoise", "racer-pacer-watch"}
    ds = dossiers(st)
    # the watch is a prop, and the silent onlookers get no page
    assert [d.member.id for d in ds] == ["hare", "tortoise"]
    hare = ds[0]
    assert hare.lines == 4 and not hare.voice_only
    assert 1 <= len(hare.poses) <= 4
    # free-text poses are grouped by the library pose the blocking stages them with
    lib = library()
    assert all(u.pose in lib.poses for u in hare.poses)
    running = next(u for u in hare.poses if u.pose == "running")
    assert {"sprinting", "sprinting-while-tapping-watch"} <= set(running.slugs)
    tortoise = ds[1]
    assert {u.body for u in tortoise.poses} == {"quadruped"}


def test_a_speaking_group_gets_a_page_with_group_mannequins(project):
    _add_line(project, "start-line-showoff", "onlookers", TextKind.SHOUT)
    ds = {d.member.id: d for d in dossiers(Store(project))}
    crowd = ds["onlookers"]
    assert crowd.poses and {u.body for u in crowd.poses} == {"group"}
    page = next(p for p in dossier_pages(project, LOOK, 1920, 1080, "#fff")
                if p.id == "cast-onlookers")
    text = " ".join(line.text for n in page.walk() if hasattr(n, "lines") for line in n.lines)
    assert "a group of 5" in text


def test_voice_only_speaker_gets_a_page_without_art_or_poses(project):
    st = Store(project)
    cast = st.cast()
    cast.members.append(CastMember(id="narrator", name="The Narrator", role=Role.NARRATOR,
                                   product_user=False, summary="Tells the tale, unseen."))
    yamlio.write_model(st.path(Cast), cast)
    ch = st.character("tortoise").model_copy(update={"id": "narrator", "name": "The Narrator"})
    yamlio.write_model(st.path(Character, "narrator"), ch)
    _add_line(project, "start-line-showoff", "narrator", TextKind.CAPTION)
    d = next(d for d in dossiers(st) if d.member.id == "narrator")
    assert d.voice_only and d.poses == []
    page = next(p for p in dossier_pages(project, LOOK, 1920, 1080, "#fff")
                if p.id == "cast-narrator")
    assert _assets(page) == []
    text = " ".join(line.text for n in page.walk() if hasattr(n, "lines") for line in n.lines)
    assert "Voice only" in text and "Heard, never seen" in text


def test_art_prefers_the_generative_sheet_then_the_svg_model(project):
    st = Store(project, LOOK)
    model = st.character_model_path("hare")
    model.parent.mkdir(parents=True, exist_ok=True)
    model.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 200">'
                     '<rect width="100" height="200" fill="#c96"/></svg>', encoding="utf-8")

    def art(page):
        return next(a for a in _assets(page) if a.ref.endswith("-art"))

    page = dossier_pages(project, LOOK, 1920, 1080, "#fff")[0]
    assert art(page).source == model
    Image.new("RGB", (300, 200), "#88aacc").save(st.character_sheet_path("hare"))
    a = art(dossier_pages(project, LOOK, 1920, 1080, "#fff")[0])
    assert a.source == st.character_sheet_path("hare")
    assert a.w / a.h == pytest.approx(1.5)  # fitted to the sheet's aspect, never cropped
    page = dossier_pages(project, LOOK, 1920, 1080, "#fff")[0]
    tiles = [t for t in _assets(page) if "-pose-" in t.ref]
    # a wide sheet takes half the page, and the pose strip goes under it
    assert tiles and all(t.y > a.y + a.h and t.x + t.w <= a.x + a.w + 1 for t in tiles)


def test_portrait_clay_is_byte_reproducible_and_cached(project):
    ch = Store(project).character("hare")
    a = png_bytes(render_portrait(portrait(ch, "napping", "lying")).clay)
    b = png_bytes(render_portrait(portrait(ch, "napping", "lying")).clay)
    assert a == b
    d = dossiers(Store(project))[0]
    tile = pose_tile(project, d, d.poses[0])
    first = tile.read_bytes()
    tile.unlink()
    assert pose_tile(project, d, d.poses[0]).read_bytes() == first


def test_dossiers_come_before_the_listings_and_rerender_identically(project):
    run_stages(Context(project), [LookStage()])
    a = render(project, LOOK, ["svg"], FontMode.OUTLINE, appendix=True)
    b = render(project, LOOK, ["svg"], FontMode.OUTLINE, appendix=True)
    for fa, fb in zip(a.files, b.files):
        assert fa.read_bytes() == fb.read_bytes()
    labels = []
    for f in a.files:
        svg = f.read_text("utf-8")
        labels.append("cast" if 'id="cast-' in svg else
                      "listing" if 'id="appendix-' in svg else "other")
    assert labels.count("cast") == 2
    assert max(i for i, x in enumerate(labels) if x == "cast") < labels.index("listing")
