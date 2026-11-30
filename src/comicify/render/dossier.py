"""Appendix character dossiers: one page per speaking character, before the source listings.

Each page shows the character's art for the look (a generative look's `sheet.png`, else
the SVG look's `model.svg`), a bio, personality, motivation and voice, and a strip of
clay mannequins in the poses the shot list actually gives them, rendered by the blocking
code (free and byte-reproducible). Everything comes from existing intermediates:

    bio            ← cast.yaml `summary` (the cast stage already writes one per member)
    role, product  ← cast.yaml `role`, `product_user` (+ product.yaml `name`)
    personality,
    motivation,
    voice          ← characters/<id>.yaml
    pose strip     ← shotlist.yaml poses → the blocking's library pose (`blocked_pose`)

Who gets a page: every cast member who speaks (any non-SFX text naming them as
`speaker`), in cast order. A speaker who never appears in a panel is voice-only: a page
without art or poses. A speaking group (a chorus) gets a page whose strip shows the
group's mannequins; a silent group gets none.
"""

from __future__ import annotations

import hashlib
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

from ..blocking import Blocking, png_bytes, portrait, render_portrait
from ..blocking.plan import VERSION as BLOCKING_VERSION, blocked_pose, group_size
from ..fonts import REGISTRY
from ..models.cast import CastMember, Character, Role
from ..models.shotlist import ShotList, TextKind
from ..project import Project
from ..store import Store
from . import text as tx
from .scene import Asset, Group, Paint, PathNode, Rect, ScenePage, Text, TextLine

MAX_POSES = 4
TILE_W, TILE_H = 320, 360  # px of each clay tile (resampled into the page box)
DOSSIER_VERSION = 1  # bump when the tile framing changes: cached tiles re-render

INK, MUTED, RULE, CARD = "#24292f", "#6e7781", "#8c959f", "#f7f7f7"
ROLE_LABEL = {Role.PROTAGONIST: "Protagonist", Role.ANTAGONIST: "Antagonist", Role.FOIL: "Foil",
              Role.SUPPORTING: "Supporting", Role.CHORUS: "Chorus", Role.NARRATOR: "Narrator"}


@dataclass
class PoseUse:
    pose: str  # library pose (what the mannequin shows)
    body: str
    slug: str  # the first shot-list pose blocked this way
    stance: str
    slugs: list[str] = field(default_factory=list)  # every shot-list pose blocked this way
    panels: list[str] = field(default_factory=list)


@dataclass
class Dossier:
    member: CastMember
    character: Character
    lines: int  # text elements spoken
    speaks_in: list[str]  # panel ids
    appears_in: list[str]  # panel ids
    poses: list[PoseUse]

    @property
    def voice_only(self) -> bool:
        return not self.appears_in


def speakers(shotlist: ShotList) -> dict[str, list[str]]:
    """Speaker id → panels they speak in (first-appearance order; SFX excluded)."""
    out: dict[str, list[str]] = {}
    for p in shotlist.panels:
        for t in p.text:
            if t.speaker and t.kind != TextKind.SFX:
                panels = out.setdefault(t.speaker, [])
                if p.id not in panels:
                    panels.append(p.id)
    return out


def dossiers(store: Store) -> list[Dossier]:
    shotlist = store.shotlist()
    speaking = speakers(shotlist)
    out = []
    for m in store.cast().members:
        if m.id not in speaking or not store.path(Character, m.id).exists():
            continue
        ch = store.character(m.id)
        lines = sum(1 for p in shotlist.panels for t in p.text
                    if t.speaker == m.id and t.kind != TextKind.SFX)
        appears, uses = [], {}
        for p in shotlist.panels:
            for c in p.characters:
                if c.character != m.id:
                    continue
                if p.id not in appears:
                    appears.append(p.id)
                body, pose = blocked_pose(ch, c.pose, str(c.stance), m.is_group)
                use = uses.setdefault(pose, PoseUse(pose, body, c.pose, str(c.stance)))
                if c.pose not in use.slugs:
                    use.slugs.append(c.pose)
                if p.id not in use.panels:
                    use.panels.append(p.id)
        # The most-used poses, in first-use order.
        top = sorted(uses.values(), key=lambda u: -len(u.panels))[:MAX_POSES]
        poses = [u for u in uses.values() if u in top]
        out.append(Dossier(m, ch, lines, speaking[m.id], appears, poses))
    return out


def pose_tile(project: Project, d: Dossier, use: PoseUse) -> Path:
    """The clay mannequin for one pose, cached by its blocking data (free to rebuild)."""
    b: Blocking = portrait(d.character, use.slug, use.stance, d.member.is_group,
                           width=TILE_W, height=TILE_H)
    key = hashlib.sha256(f"{DOSSIER_VERSION}:{BLOCKING_VERSION}:{b.model_dump_json()}"
                         .encode()).hexdigest()[:24]
    path = project.cache_dir / "dossier" / f"{key}.png"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(png_bytes(render_portrait(b).clay))
        tmp.replace(path)
    return path


def character_art(store: Store, cid: str) -> Path | None:
    """The look's picture of the character: a generative sheet, else the SVG model."""
    for p in (store.character_sheet_path(cid), store.character_model_path(cid)):
        if p.exists():
            return p
    return None


def _aspect(src: Path) -> float | None:
    """A raster's width ÷ height (None for SVG: its viewBox is fitted inside the box)."""
    if src.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
        return None
    from PIL import Image
    with Image.open(src) as im:
        return im.width / im.height


def _fit(aspect: float | None, x: float, y: float, w: float,
         h: float) -> tuple[float, float, float, float]:
    """The largest box of the art's aspect inside (x, y, w, h), centered, top-aligned."""
    if not aspect:
        return x, y, w, h  # SVG: its own viewBox is fitted (meet) inside the box
    bw, bh = (w, w / aspect) if w / h < aspect else (h * aspect, h)
    return x + (w - bw) / 2, y, bw, bh


def _role_line(d: Dossier, product: str | None) -> str:
    m = d.member
    bits = [ROLE_LABEL.get(m.role, str(m.role).title())]
    if m.is_group:
        bits.append(f"a group of {group_size(d.character)}")
    if m.product_user:
        bits.append(f"uses {product}" if product else "uses the product")
    bits.append(d.character.visual.species)
    return " · ".join(bits)


def _appearance(d: Dossier) -> str:
    n = len(d.speaks_in)
    speaks = f"{d.lines} line{'s' * (d.lines != 1)} in {n} panel{'s' * (n != 1)}"
    if d.voice_only:
        return f"Heard, never seen: {speaks}, always off-panel."
    a = len(d.appears_in)
    return f"Appears in {a} panel{'s' * (a != 1)}; {speaks}."


def dossier_page(project: Project, store: Store, d: Dossier, n: int, total: int,
                 width: int, height: int, paper: str, product: str | None) -> ScenePage:
    s = height / 1080
    margin, gap = 48 * s, 40 * s
    root = Group(label=f"cast-{d.member.id}")
    head_face = REGISTRY.resolve("Bangers", 400)
    root.add(Text([TextLine(margin, margin + 40 * s, f"Appendix — the cast ({n}/{total})")],
                  head_face, 40 * s, INK))
    root.add(PathNode(f"M{margin},{margin + 54 * s} H{width - margin}",
                      Paint(stroke=RULE, width=1.2 * s)))
    top, bottom = margin + 80 * s, height - margin
    inner_w, inner_h = width - 2 * margin, bottom - top
    portrait_page = width < height

    # Left (or top, on a portrait page): the look's art of the character. A wide sheet
    # takes half the page and the pose strip goes under it; a tall model takes a third
    # and the strip goes under the text.
    art = None if d.voice_only else character_art(store, d.member.id)
    aspect = _aspect(art) if art is not None else None
    wide = not portrait_page and aspect is not None and aspect >= 1.4
    art_w = inner_w * (1.0 if portrait_page else 0.5 if wide else 0.36)
    art_h = inner_h * 0.40 if portrait_page else art_w / aspect if wide else inner_h
    if art is not None:
        x, y, w, h = _fit(aspect, margin, top, art_w, art_h)
        root.add(Asset(f"dossier-{d.member.id}-art", art, x, y, w, h))
    else:
        root.add(Rect(margin, top, art_w, art_h,
                      Paint(CARD, stroke=RULE, width=1.2 * s, dash=f"{8 * s},{6 * s}"),
                      rx=8 * s))
        note = ("Voice only: never drawn" if d.voice_only else
                "No character art for this look yet")
        nb = tx.block(note, tx.Font(REGISTRY.resolve("Work Sans", 400), 22 * s), art_w * 0.8)
        root.add(nb.place(margin + art_w / 2, top + art_h / 2 - nb.height / 2, MUTED))

    if portrait_page:
        x0, y0, col_w = margin, top + art_h + gap, inner_w
    else:
        x0, y0, col_w = margin + art_w + gap, top, inner_w - art_w - gap

    # The pose strip: under the wide art, else at the bottom of the text column.
    strip_h = 0.0 if d.voice_only or not d.poses else min(inner_h * 0.36, 330 * s)
    if wide:
        sx, sw = margin, art_w
        strip_h = min(strip_h, bottom - (top + art_h + gap)) if strip_h else 0.0
        text_bottom = bottom
    else:
        sx, sw = x0, col_w
        text_bottom = bottom - (strip_h + gap if strip_h else 0)

    c = d.character
    fields = [("Personality", ", ".join(c.personality)), ("Motivation", c.motivation),
              ("Voice", c.voice.style)]
    samples = [f"“{line}”" for line in c.voice.sample_lines[:3]]

    def body(scale: float) -> tuple[list, float]:
        name_f = tx.Font(head_face, 64 * s * scale)
        reg = tx.Font(REGISTRY.resolve("Work Sans", 400), 21 * s * scale)
        bold = tx.Font(REGISTRY.resolve("Work Sans", 700), 14 * s * scale)
        quote = tx.Font(REGISTRY.resolve("Comic Neue", 700), 21 * s * scale)
        nodes, y = [], y0
        for text, font, color, after in (
                (c.name, name_f, INK, 2), (_role_line(d, product), reg.scaled(0.9), MUTED, 14),
                (d.member.summary, reg.scaled(1.1), INK, 18)):
            b = tx.block(text, font, col_w)
            nodes.append(b.place(x0, y, color, align="left"))
            y += b.height + after * s * scale
        for label, value in fields:
            lb = tx.block(label.upper(), bold, col_w)
            nodes.append(lb.place(x0, y, MUTED, align="left"))
            y += lb.height + 2 * s
            vb = tx.block(value, reg, col_w)
            nodes.append(vb.place(x0, y, INK, align="left"))
            y += vb.height + 12 * s * scale
        for q in samples:
            qb = tx.block(q, quote, col_w - 18 * s)
            nodes.append(qb.place(x0 + 18 * s, y, INK, align="left"))
            y += qb.height + 4 * s * scale
        y += 8 * s * scale
        ab = tx.block(_appearance(d), reg.scaled(0.9), col_w)
        nodes.append(ab.place(x0, y, MUTED, align="left"))
        return nodes, y + ab.height

    scale = 1.0
    nodes, y_end = body(scale)
    while y_end > text_bottom and scale > 0.6:
        scale = round(scale - 0.05, 2)
        nodes, y_end = body(scale)
    root.add(*nodes)

    if strip_h:
        mono = tx.Font(REGISTRY.resolve("JetBrains Mono", 400), 13 * s)
        bold = tx.Font(REGISTRY.resolve("Work Sans", 700), 14 * s)
        sy = bottom - strip_h
        lb = tx.block("POSES IN THE SHOT LIST (CLAY BLOCKING)", bold, sw)
        root.add(lb.place(sx, sy, MUTED, align="left"))
        sy += lb.height + 6 * s
        caption_h = mono.line_height * 2 + 6 * s
        k = MAX_POSES
        tgap = 14 * s
        tile_h = bottom - sy - caption_h
        tile_w = min(tile_h * TILE_W / TILE_H, (sw - tgap * (k - 1)) / k)
        tile_h = tile_w * TILE_H / TILE_W
        for i, use in enumerate(d.poses):
            tx0 = sx + i * (tile_w + tgap)
            root.add(Asset(f"dossier-{d.member.id}-pose-{i}", pose_tile(project, d, use),
                           tx0, sy, tile_w, tile_h))
            cap = textwrap.wrap(", ".join(use.slugs), max(8, int(tile_w / mono.width("M"))),
                                max_lines=2, placeholder=" …")
            lines = [TextLine(tx0, sy + tile_h + 4 * s + mono.ascent + j * mono.line_height, t)
                     for j, t in enumerate(cap)]
            root.add(Text(lines, mono.face, mono.size, INK))

    return ScenePage(f"cast-{d.member.id}", width, height, paper, root)


def dossier_pages(project: Project, look: str, width: int, height: int,
                  paper: str) -> list[ScenePage]:
    store = Store(project, look)
    try:
        product = store.product().name
    except FileNotFoundError:
        product = None
    ds = dossiers(store)
    return [dossier_page(project, store, d, i, len(ds), width, height, paper, product)
            for i, d in enumerate(ds, 1)]
