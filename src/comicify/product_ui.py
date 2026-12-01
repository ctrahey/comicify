"""Product screens on the page (Phase 4): what reaches the prompt, how each screen is drawn,
what the verify call checks it against, and the editorial lints that keep the shot list and
product.yaml in agreement.

Only on-screen words ever leave product.yaml: a screen reaches the image model as its device
plus each element's words with its role (E17b's `SCREEN_UI`). `purpose`, element `note`s,
the device's parenthetical and screen ids in a description never do.

**How a screen is drawn** (one rule, `screen_plan`):

- **composite** — the screen is copied in exactly, by code, never drawn by the model:
  every insert or extreme close-up of a product device showing a screen, and every screen
  with an author `reference_image` (D4). The panel is still painted (the wrist, the device,
  the scene), but image 1 carries the device with a flat key-magenta screen; the model keeps
  it blank, and code fills the drawn screen shape with the code-drawn screen (or the
  reference image). Exact text matters most where the screen *is* the panel, and a model
  spells short UI strings wrong often enough (E17b: a company name and an email domain each lost a letter) that an
  insert can't rely on it.
- **drawn** — the model draws the screen from its words: medium, wide and over-the-shoulder
  shots, where the device is part of the action (at an angle, in a paw, partly covered) and
  a flat composite would look pasted on. The verify call reads the screen and code compares
  the reading with product.yaml; a mismatch earns one re-roll.

A screen must be **legible** (and the prompt asks for it large) in inserts, extreme
close-ups, close-ups, over-the-shoulder shots and wherever the shot list scales the device up
(`placement.scale` ≥ 1.5); elsewhere an unreadable small screen is fine, but wrong words on
it are not.
"""

from __future__ import annotations

import difflib
import math
import re
from dataclasses import dataclass, field

from .models.product import Screen, ScreenElement, ScreenElementKind, SubjectProduct
from .models.scenery import Prop, Props
from .models.shotlist import Panel, Shot

K = ScreenElementKind
COMPOSITE_SHOTS = {Shot.INSERT, Shot.EXTREME_CLOSE_UP}
LEGIBLE_SHOTS = {Shot.INSERT, Shot.EXTREME_CLOSE_UP, Shot.CLOSE_UP, Shot.OVER_THE_SHOULDER}
LARGE_SCALE = 1.5
KEY_COLOR = (255, 0, 255)  # the blank screen the model keeps for a composite
KEY_HEX = "#FF00FF"
SCREEN_VERSION = 9  # bump when the screen rule, compositing or comparison changes
_TONE = {"accent": "highlighted", "positive": "green", "negative": "red"}
_SLUG = re.compile(r"\b[a-z0-9]+(?:-[a-z0-9]+)+\b")
_QUOTED = re.compile(r"(?<![A-Za-z])['\"‘“]([^'\"’”]{2,}?)['\"’”](?![A-Za-z])")


# --- the panel's screen ----------------------------------------------------------------


@dataclass(frozen=True)
class ScreenPlan:
    prop: str
    screen: str
    device: str  # the device in plain words ("watch face"), no parenthetical
    mode: str  # "composite" | "drawn"
    legible: bool
    held_by: str | None = None


def screen_prop(panel: Panel, props: Props | None = None):
    """The panel's prop that shows a screen (the first one), or None."""
    return next((pp for pp in panel.props if pp.screen), None)


def screen_plan(panel: Panel, product: SubjectProduct, props: Props | None = None
                ) -> ScreenPlan | None:
    pp = screen_prop(panel, props)
    if pp is None:
        return None
    s = screens_by_id(product).get(pp.screen)
    if s is None:
        return None
    shot = Shot(panel.shot)
    mode = "composite" if (shot in COMPOSITE_SHOTS or s.reference_image) else "drawn"
    large = bool(pp.placement and pp.placement.scale >= LARGE_SCALE)
    legible = mode == "composite" or shot in LEGIBLE_SHOTS or large
    return ScreenPlan(prop=pp.prop, screen=s.id, device=device_words(s), mode=mode,
                      legible=legible, held_by=pp.held_by)


def screens_by_id(product: SubjectProduct) -> dict[str, Screen]:
    return {s.id: s for s in product.screens}


def device_words(s: Screen) -> str:
    """'phone (companion app)' → 'phone': the parenthetical is an author note."""
    return re.sub(r"\s*\(.*?\)", "", s.device or "screen").strip() or "screen"


def _article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


# --- words ------------------------------------------------------------------------------


def ui_words(s: Screen) -> list[str]:
    """The screen's elements as the words on it, each with its role (E17b `SCREEN_UI`)."""
    out = [f"'{s.title}' as the title bar"] if s.title else []
    for e in s.elements:
        lab, con, k = e.label, e.content, e.kind
        if k == K.BUTTON:
            tone = _TONE.get(str(e.tone), "")
            out.append(f"{_article(tone or 'b')} {tone + ' ' if tone else ''}'{lab or con}' button")
        elif k == K.HEADLINE:
            out.append(f"'{con or lab}' as the heading")
        elif k == K.NOTIFICATION:
            out.append(f"a '{lab}' notification reading '{con}'" if lab and con
                       else f"a '{con or lab}' notification")
        elif k == K.IMAGE:  # the label names the picture (or is its file name)
            out.append(f"an attached photo '{lab}' showing '{con}'" if lab and "." in lab
                       else f"a {lab + ' ' if lab else ''}picture" + (f" showing '{con}'"
                                                                     if con else ""))
        elif k == K.CHART:
            out.append(f"a bar labelled '{lab}' with the value '{con}'" if lab and con
                       else f"a chart: '{con or lab}'")
        elif k == K.GAUGE:
            out.append(f"a '{lab}' meter at '{con}'" if lab and con else f"a meter '{con or lab}'")
        elif k == K.ICON:
            out.append(f"a small '{lab or con}' icon")
        elif k == K.LIST:
            items = [x.strip() for x in (con or lab or "").split(",") if x.strip()]
            out.append("a list: " + ", ".join(f"'{x}'" for x in items))
        else:
            out.append(f"'{lab}: {con}'" if lab and con else f"'{lab or con}'")
    return [w for w in out if w.strip("' ")]


def screen_ui(s: Screen, plan: ScreenPlan, holder: str | None = None,
              sized: bool = False) -> str:
    """The panel prompt's screen sentence(s). `holder`: the wearer's name, if any. `sized`:
    the prompt states the device's planned size elsewhere, so it isn't called large."""
    dev = plan.device
    if plan.mode == "composite":
        worn = ""
        if holder and "watch" in dev:
            worn = (f", strapped to {holder}'s wrist: the light gray arm shape in image 1 is "
                    f"{holder}'s own furry forearm reaching in from the bottom edge")
        elif holder:
            worn = f", in {holder}'s hand"
        big = "clearly visible" if sized else "large and clearly visible"
        return (f"The {dev} is {big}{worn}, exactly where it is in image "
                f"1. Its "
                f"screen is a blank, flat, solid magenta ({KEY_HEX}) area, exactly as in image "
                f"1: keep it perfectly flat magenta, with no text, icons, reflections or "
                f"shading on it, and no magenta glow or colored light spilling around the "
                f"device; the screen is filled in later.")
    size = "large and legible" if plan.legible else "legible"
    return (f"The {dev}'s screen is {size}: {_article(dev)} {dev} showing a plain app "
            f"interface with the words " + "; ".join(ui_words(s)) + ". Besides these and small "
            "interface labels, nothing is written on the screen: no notes, sentences or "
            "captions.")


@dataclass(frozen=True)
class ScreenText:
    """One literal string the screen displays."""

    text: str
    required: bool  # must be read on a legible screen
    chrome: bool = False  # a title, heading or notification: interfaces repeat these


def screen_texts(s: Screen) -> list[ScreenText]:
    out = [ScreenText(s.title, True, True)] if s.title else []
    for e in s.elements:
        chrome = e.kind in (K.HEADLINE, K.NOTIFICATION)
        for t, req in _element_texts(e):
            if t and t.strip():
                out.append(ScreenText(t.strip(), req and len(_norm(t)) >= 2, chrome))
    return out


def _element_texts(e: ScreenElement) -> list[tuple[str | None, bool]]:
    if e.kind in (K.ICON, K.IMAGE, K.MAP):  # pictures: their words may or may not show
        return [(e.label, False), (e.content, False)]
    if e.kind == K.LIST:
        return [(x, True) for x in (e.content or e.label or "").split(",")]
    return [(e.label, True), (e.content, True)]


def strip_ids(text: str) -> str:
    """Drop machine ids from prose: "(billing-detail)" is a reference, not a picture."""
    return re.sub(r"\s*\((?:[a-z0-9]+-)+[a-z0-9]+\)", "", text)


_LEAD_VERBS = ("confirms", "shows", "reads", "displays", "says", "showing", "reading",
               "displaying", "with")


def composite_description(text: str) -> str:
    """A composite panel's description without the screen's words (the model keeps the
    screen blank): everything before the first quote or colon, minus a dangling verb."""
    text = strip_ids(text)
    ends = [i for i in (text.find(":"), *(m.start() for m in _QUOTED.finditer(text))) if i >= 0]
    cut = text[:min(ends)] if ends else text
    words = cut.strip().rstrip(",;").split()
    while words and words[-1].lower().strip(",;") in _LEAD_VERBS:
        words.pop()
    return " ".join(words).rstrip(",;")


# --- comparing what verify read with product.yaml ---------------------------------------


def _norm(text: str | None) -> str:
    t = (text or "").lower().replace("’", "'")
    t = re.sub(r"[^a-z0-9@$%:.!?'&+ -]+", " ", t)
    t = re.sub(r"(?<=\D)[.!?]+|[.!?]+(?=\s|$)", " ", t)
    return " ".join(t.split())


def _find(needle: str, hay: str) -> bool:
    return bool(needle) and re.search(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])",
                                      hay) is not None


def _fuzzy(needle: str, items: list[str]) -> tuple[float, str]:
    """Best similarity of `needle` to any same-length word window of the read items."""
    best = (0.0, "")
    n = len(needle.split())
    for it in items:
        ws = it.split()
        for i in range(max(1, len(ws) - n + 1)):
            win = " ".join(ws[i:i + n])
            r = difflib.SequenceMatcher(None, needle, win).ratio()
            if r > best[0]:
                best = (r, win)
    return best


NEAR = 0.72  # similarity above which a read string is the listed one, misspelled
NOTE_WORDS = 3  # a read string sharing this many content words with an author note is it
_STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "at", "for", "is", "it", "its",
         "this", "that", "with", "so", "he", "she", "they", "his", "her", "be", "as", "by",
         "from", "when", "can", "will", "still"}


@dataclass
class ScreenReading:
    """What the check found, as problems ('screen: …') and plain notes."""

    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _edits(a: str, b: str) -> int:
    """Levenshtein distance (insert, delete, substitute)."""
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


MISREAD_MIN_LETTERS = 4  # a shorter word one letter off is another word ("oak"/"oat")


def misread(want: str, got: str) -> bool:
    """`got` is `want` with single-character misreads: the same words in the same order,
    each identical or one edit away, only in words of ≥4 letters without digits (a changed
    amount or count is a wrong screen, never a misread), and at most one word in three."""
    ws, gs = want.split(), got.split()
    if len(ws) != len(gs) or want == got:
        return False
    edits = 0
    for w, g in zip(ws, gs):
        if w == g:
            continue
        if (any(c.isdigit() for c in w + g) or len(w) < MISREAD_MIN_LETTERS
                or _edits(w, g) > 1):
            return False
        edits += 1
    return edits <= max(1, len(ws) // 3)


def compare_screen(read: list[str], s: Screen, product: SubjectProduct, *, legible: bool,
                   wrong: list[str] = (), read_legible: bool | None = None,
                   exact: bool = False, hidden: list[str] = ()) -> ScreenReading:
    """Free code comparison of the screen text vision read against product.yaml (Phase 4):
    misspellings, missing or duplicated fields, another screen's words, author notes. Vision
    reads what it expects (E17b), so the comparison is exact where it can be.

    Tolerated (noted, not failed): a single-character misread of a listed text (`misread`);
    a repeated title, heading or notification of up to two words on a drawn screen (an
    inbox shows "New mail" as a banner and as a header); a misspelt or garbled text on a
    screen that need not be legible (a medium shot's small drawn screen). `exact`: the
    screen was composited from code, so its words are right by construction: a text read
    wrong or not at all is vision's misreading or something in front of the glass (`hidden`:
    the listed texts vision saw covered by a hand or object), unless most of it is hidden."""
    out = ScreenReading()
    items = [_norm(r) for r in read if _norm(r)]
    hay = " | ".join(items)
    flow = " ".join(items)  # a field wrapped over two lines is read as two items
    texts = screen_texts(s)
    mine = {_norm(t.text) for t in texts}
    others = {_norm(t.text) for o in product.screens if o.id != s.id for t in screen_texts(o)}
    covered = [_norm(h) for h in hidden if _norm(h)]

    def is_hidden(n: str) -> bool:
        return any(n == h or _find(n, h) or _find(h, n) for h in covered)
    if not items:
        if legible and not (exact and covered):
            out.problems.append(f"screen: no screen text legible ({s.id} must be readable)")
        return out
    if wrong:
        out.problems.append("screen: wrong text " + "; ".join(f"'{w}'" for w in wrong)[:120])
    seen_missing = False
    required = [t for t in texts if t.required and _norm(t.text)]
    unseen = 0  # required texts an exact screen showed but vision saw covered
    for t in texts:
        n = _norm(t.text)
        if not n:
            continue
        if _find(n, hay) or _find(n, flow):
            hits = sum(1 for it in items if _find(n, it))
            occurrences = len(re.findall(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])",
                                         hay))
            longer = [m for m in mine if m != n and n in m and _find(m, hay)]
            if max(hits, occurrences) >= 2 and not longer and len(n) >= 3:
                if t.chrome and not exact and len(n.split()) <= 2:
                    out.notes.append(f"screen: '{t.text}' shows twice (a repeated "
                                     f"title or notification)")
                else:
                    out.problems.append(f"screen: '{t.text}' appears twice")
            continue
        score, got = _fuzzy(n, [*items, flow])
        if exact and is_hidden(n):
            out.notes.append(f"screen: '{t.text}' hidden by something in front of the screen")
            unseen += t.required
        elif score >= NEAR and len(n) >= 3:
            if got in mine or got in others:
                out.problems.append(f"screen: '{t.text}' reads '{got}'")  # a real other text
            elif misread(n, got):
                out.notes.append(f"screen: '{t.text}' read as '{got}' (one letter off)")
            elif exact:
                out.notes.append(f"screen: '{t.text}' read as '{got}' (the screen is exact)")
            elif not legible:
                out.notes.append(f"screen: '{t.text}' drawn as '{got}' on a small screen")
            else:
                out.problems.append(f"screen: '{t.text}' reads '{got}'")
        elif t.required and legible:
            if exact:
                out.notes.append(f"screen: '{t.text}' not read (the screen is exact)")
            else:
                out.problems.append(f"screen: '{t.text}' missing")
                seen_missing = True
    if exact and required and unseen * 2 > len(required):
        out.problems.append(f"screen: mostly hidden ({unseen} of {len(required)} texts "
                            f"covered)")
    for other in product.screens:
        if other.id == s.id:
            continue
        for t in screen_texts(other):
            n = _norm(t.text)
            if len(n) >= 4 and n not in mine and not any(n in m for m in mine) \
                    and _find(n, hay):
                out.problems.append(f"screen: '{t.text}' belongs to screen '{other.id}'")
    notes = [s.purpose] + [e.note for e in s.elements if e.note]
    for note in notes:
        nw = {w for w in _norm(note).split() if w not in _STOP and len(w) > 2}
        for it in items:
            iw = {w for w in it.split() if w not in _STOP and len(w) > 2}
            if len(nw & iw) >= min(NOTE_WORDS, max(1, len(nw))) and not any(
                    _find(m, it) for m in mine if m):
                out.problems.append(f"screen: author note on screen '{it}'")
    if seen_missing and read_legible is False:
        out.notes.append("vision called the screen hard to read")
    out.problems = list(dict.fromkeys(out.problems))
    return out


def spec_for_verify(panel: Panel, s: Screen, plan: ScreenPlan) -> dict:
    """What the verify call is told about the screen (the author note labelled as one)."""
    # A drawn screen is transcribed without its listed words: vision reads what it expects
    # (E17b silently corrected a misspelled company name and passed a duplicated line), so code compares instead.
    return {"id": s.id, "device": plan.device, "composite": plan.mode == "composite",
            "words": ui_words(s) if plan.mode == "composite" else [],
            "panel": strip_ids(" ".join(panel.description.split())),
            "notes": [x for x in [s.purpose, *(e.note for e in s.elements)] if x],
            "legible": plan.legible, "texts": [t.text for t in screen_texts(s)]}


# --- editorial lints ----------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    id: str
    targets: list[str]
    problem: str
    proposal: str
    blocking: bool


def screen_findings(panels: list[Panel], product: SubjectProduct, props: Props
                    ) -> list[Finding]:
    """A screen named in a panel's description must be its prop's screen (E17: p06 describes
    a Pay screen but its prop lists the home screen). Named by id (a slug that is a screen id or sits in
    parentheses), by a button the prop's screen lacks ("points at the Pay button"), or by
    quoting another screen's words. Blocking: the fix goes upstream (correct the prop or add
    the screen to product.yaml); the run must not pick a side."""
    known = screens_by_id(product)
    prop_of = {p.id: p for p in props.props}
    out: list[Finding] = []
    for p in panels:
        pp = screen_prop(p)
        sid = pp.screen if pp else None
        desc = p.description
        problems: list[str] = []
        if sid and sid not in known:
            problems.append(f"the prop's screen '{sid}' is not in product.yaml")
        prop = prop_of.get(pp.prop) if pp else None
        if prop and sid and prop.screens and sid not in prop.screens:
            problems.append(f"'{prop.id}' doesn't list screen '{sid}'")
        named = {m.group(0) for m in _SLUG.finditer(desc)
                 if m.group(0) in known or re.search(r"\(\s*" + re.escape(m.group(0))
                                                     + r"\s*\)", desc)}
        for n in sorted(named - {sid}):
            problems.append(f"the description names screen '{n}'"
                            + ("" if n in known else " (not in product.yaml)")
                            + (f" but the prop shows '{sid}'" if sid else
                               " but no prop shows a screen"))
        if sid in known:
            buttons = {(e.label or e.content or "").lower() for e in known[sid].elements
                       if e.kind == K.BUTTON}
            text = desc + " " + " ".join(c.action or "" for c in p.characters)
            for m in re.finditer(r"\b((?:[A-Z][\w$+-]*\s?){1,3})\s+button", text):
                b = m.group(1).strip()
                if b.lower() not in buttons:
                    problems.append(f"the description has a '{b}' button; screen '{sid}' has "
                                    + (", ".join(f"'{x}'" for x in sorted(buttons))
                                       or "no buttons"))
        for q in _QUOTED.findall(desc):
            owners = _owners(q, product)
            if owners and (sid not in owners):
                problems.append(f"the description quotes '{q}' from screen "
                                f"'{sorted(owners)[0]}'"
                                + (f" but the prop shows '{sid}'" if sid else
                                   " but no prop shows a screen"))
        for prob in dict.fromkeys(problems):
            out.append(Finding(
                id=f"screen-{p.id}", targets=[p.id], problem=f"{p.id}: {prob}.",
                proposal="Make the panel's prop show the screen the description means (add "
                         "that screen to product.yaml if it's missing), or rewrite the "
                         "description to match the prop's screen.", blocking=True))
    return out


def _owners(quote: str, product: SubjectProduct) -> set[str]:
    """Screens whose listed words make up a quoted phrase ('WAKE UP! SPRINT NOW!').

    A single word matches only a whole screen text ('Pay', 'DRAFT'), never a word inside a
    longer one: a label quoted in a scene ("the node strip lights 'Parse'") is not the
    workflow chart that happens to contain it ("Email > Vendor > Parse > …")."""
    q = _norm(quote)
    if len(q) < 3:
        return set()
    out = set()
    for s in product.screens:
        for t in screen_texts(s):
            n = _norm(t.text)
            if len(n) < 3:
                continue
            if n == q or (_find(n, q) and " " in n) or (_find(q, n) and " " in q):
                out.add(s.id)
    return out


def feature_findings(story, panels: list[Panel], product: SubjectProduct) -> list[Finding]:
    """A beat that demonstrates a feature (`beat.features`) must show one of that feature's
    screens in at least one of its panels: the reader should see the product do it."""
    feats = {f.id: f for f in product.features}
    by_beat: dict[str, list[Panel]] = {}
    for p in panels:
        by_beat.setdefault(p.beat, []).append(p)
    out = []
    for b in story.beats:
        shown = {pp.screen for p in by_beat.get(b.id, []) for pp in p.props if pp.screen}
        for fid in b.features:
            f = feats.get(fid)
            if f is None or not f.screens or shown & set(f.screens):
                continue
            ids = [p.id for p in by_beat.get(b.id, [])]
            out.append(Finding(
                id=f"feature-{b.id}-{fid}", targets=[b.id, *ids],
                problem=f"Beat '{b.id}' demonstrates '{f.name}', but none of its panels "
                        f"({', '.join(ids) or 'none'}) shows its screen "
                        f"({', '.join(f.screens)}).",
                proposal=f"Show one of {', '.join(f.screens)} on the device in one of the "
                         f"beat's panels (an insert reads best), or drop '{fid}' from the "
                         f"beat if it doesn't demonstrate the feature.", blocking=False))
    return out


def preflight(store) -> tuple[list[Finding], list[Finding]]:
    """(blocking, warnings) for a paid render."""
    from .models import Story
    panels, product, props = store.shotlist().panels, store.product(), store.props()
    blocking = screen_findings(panels, product, props)
    warn = (feature_findings(store.story(), panels, product)
            if store.path(Story).exists() else [])
    return blocking, warn


def prop_device(props: Props, prop_id: str) -> Prop | None:
    return next((p for p in props.props if p.id == prop_id), None)


# --- compositing the exact screen into the art ---------------------------------------------


KEY_MIN_SHARE = 0.2  # key pixels needed, as a share of the planned screen area
KEY_PAD = 3  # px the screen extends under the key mask's antialiased fringe


def key_mask(im):
    """Pixels the model left key magenta (strongly red + blue, little green)."""
    import numpy as np
    a = np.asarray(im.convert("RGB")).astype(np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    return (r > 150) & (b > 150) & (g < 110) & (np.abs(r - b) < 100) & (r - g > 90)


KEY_GROW_STEPS = 3  # times the key search area widens when the key runs past it


def _touching(mask, reg, size) -> str:
    """The sides ('l', 't', 'r', 'b') where key pixels reach the search area's border
    (and the border is not the image's own edge)."""
    W, H = size
    x0, y0, x1, y1 = reg
    out = ""
    if x0 > 0 and mask[y0:y1, x0].any():
        out += "l"
    if y0 > 0 and mask[y0, x0:x1].any():
        out += "t"
    if x1 < W and mask[y0:y1, x1 - 1].any():
        out += "r"
    if y1 < H and mask[y1 - 1, x0:x1].any():
        out += "b"
    return out


KEY_DENSE = 0.2  # a screen row/column holds at least this share of the fullest one's key px


def _dense_box(mask) -> list[int]:
    """The key-colored screen's box: the span of rows and columns dense with key pixels.
    Scattered key-colored art (magenta dots in a circuit backdrop) adds a few pixels per
    column and would stretch a percentile box far past the drawn screen."""
    import numpy as np
    cols, rows = mask.sum(0), mask.sum(1)
    xs = np.nonzero(cols >= KEY_DENSE * cols.max())[0]
    ys = np.nonzero(rows >= KEY_DENSE * rows.max())[0]
    return [int(xs[0]), int(ys[0]), int(xs[-1]) + 1, int(ys[-1]) + 1]


def composite_screen(art, window, rect, glass, raster):
    """Fill the screen the model kept blank with the exact screen.

    `glass`: the planned screen, panel-normalized [x0, y0, x1, y1] (None: search the whole
    image, for a reference-image screen outside an insert); `raster(w, h)` draws the screen.
    Returns (image, the screen as found in 0–1 of the art or None, a note). With no key
    color found, the screen goes where it was planned (rounded), so the page still carries
    the exact words; the caller fails the take."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter
    art = art.convert("RGB")
    W, H = art.size
    x0, y0, x1, y1 = window
    if glass is not None:
        sx, sy = (x1 - x0) / rect.w, (y1 - y0) / rect.h
        g = [x0 + glass[0] * rect.w * sx, y0 + glass[1] * rect.h * sy,
             x0 + glass[2] * rect.w * sx, y0 + glass[3] * rect.h * sy]
        gw, gh = g[2] - g[0], g[3] - g[1]
        reg = [max(0, int(g[0] - gw * .35)), max(0, int(g[1] - gh * .35)),
               min(W, int(g[2] + gw * .35) + 1), min(H, int(g[3] + gh * .35) + 1)]
        planned_area = gw * gh
    else:
        g, reg, planned_area = None, [0, 0, W, H], None
    mask = np.zeros((H, W), dtype=bool)
    for _ in range(KEY_GROW_STEPS + 1):
        mask[:] = False
        mask[reg[1]:reg[3], reg[0]:reg[2]] = key_mask(art.crop(tuple(reg)))
        grow = _touching(mask, reg, (W, H))
        if not grow or g is None:
            break
        # the drawn screen runs past the search area (drawn larger than planned): widen
        # toward the sides it touches, so no strip of key color is left unfilled
        gw, gh = g[2] - g[0], g[3] - g[1]
        reg = [max(0, int(reg[0] - gw * .5)) if "l" in grow else reg[0],
               max(0, int(reg[1] - gh * .5)) if "t" in grow else reg[1],
               min(W, int(reg[2] + gw * .5) + 1) if "r" in grow else reg[2],
               min(H, int(reg[3] + gh * .5) + 1) if "b" in grow else reg[3]]
    n = int(mask.sum())
    need = KEY_MIN_SHARE * planned_area if planned_area else 400
    out = art.copy()
    if n < need:
        if g is None:
            return out, None, "no key-color screen found; nothing composited"
        bx = [round(v) for v in g]
        scr = raster(max(8, bx[2] - bx[0]), max(8, bx[3] - bx[1]))
        m = Image.new("L", scr.size, 0)
        ImageDraw.Draw(m).rounded_rectangle([0, 0, scr.width - 1, scr.height - 1],
                                            radius=round(min(scr.size) * .12), fill=255)
        out.paste(scr, (bx[0], bx[1]), m)
        return out, None, (f"no key-color screen found ({n} px); the screen was placed where "
                           f"planned")
    bx = _dense_box(mask)
    stray = np.ones_like(mask)
    stray[bx[1]:bx[3], bx[0]:bx[2]] = False
    mask[stray] = False  # key-colored art outside the screen (glowing dots) isn't screen
    p = KEY_PAD
    box = [max(0, bx[0] - p), max(0, bx[1] - p), min(W, bx[2] + p), min(H, bx[3] + p)]
    # the words go where the reader sees them: a drawn screen the panel's frame cuts gets
    # the screen laid out in its visible part, so no word is cut by the frame
    vis = [max(box[0], math.ceil(x0)), max(box[1], math.ceil(y0)),
           min(box[2], math.floor(x1)), min(box[3], math.floor(y1))]
    fitted = vis != box and vis[2] - vis[0] >= 8 and vis[3] - vis[1] >= 8
    if fitted:
        box = vis
    m = Image.fromarray((mask[box[1]:box[3], box[0]:box[2]] * 255).astype(np.uint8))
    m = m.filter(ImageFilter.MaxFilter(2 * p - 1))  # cover the antialiased fringe
    scr = raster(box[2] - box[0], box[3] - box[1])
    out.paste(scr, (box[0], box[1]), m)
    found = (bx[0] / W, bx[1] / H, bx[2] / W, bx[3] / H)
    share = n / planned_area if planned_area else 1.0
    return out, found, (f"screen composited into the drawn screen at {bx} ({share:.0%} of "
                        f"the planned area)" + (f"; laid out in its visible part {box} (the "
                                                f"frame cuts the drawn screen)" if fitted
                                                else ""))
