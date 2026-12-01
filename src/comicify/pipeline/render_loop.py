"""One panel's render loop (the paid part of Phase 3), sequential retry, then pass or flag.

Per attempt (`research/05`–`07`):

1. render from the lettered layout (image 1) + the character sheets;
2. remove the model's copies of the lettering (one edit call); only ours reach the page;
3. register: match the render's balloon shapes to the layout's to choose the crop;
4. vision-faces on the cleaned art → faces, screens, devices in panel px; detections far
   from the 3D plan are asked again once, and still far fails the attempt;
5. our letters: tails re-aimed at the speakers as drawn, SFX moved off screens and faces,
   the geometric face test, and a balloon the art put a face under moved (≤15%);
6. vision-verify on the finished panel (art + our letters); geometry decides face coverage.

A failed attempt is re-rendered (a new sample), up to MAX_ATTEMPTS; then the panel is
flagged with a note and the best attempt is used, never silently accepted. Every image
call and vision call is cached by content, so an unchanged re-run is free and identical.
"""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

from .. import yamlio
from ..compiler import _render, stated_group_size
from ..lettering import shapes
from ..lettering.layout import Rect, chains
from ..lettering.postart import (
    aim_tails, clear_sfx, consistent, covered_faces, face_cover, far_from_plan, fit_window,
    inset_frame, nearer_plan, nudge, register, sides_swapped, tail_boxes, to_panel,
)
from ..models import Character, Dialogue
from ..models.lettering import Attempt, Letter, PanelCheck, PanelLayout
from ..usage import Usage
from .blocking import load_layout, speech
from ..budget import SpendCapReached
from .core import Context, Output
from .vision import CastEntry, Line, problems, vision_version

MAX_ATTEMPTS = 3
REFUSAL_RETRIES = 2  # content-policy refusals asked again per attempt (not billed)
REMOVE_TEMPLATE = "panel-render/remove.md.j2"
POSTART_VERSION = 6
VERIFY_MAX_SIDE = 1400


def _version() -> str:
    from ..compiler import template_digest
    return f"loop{POSTART_VERSION}:{vision_version()}:{template_digest(REMOVE_TEMPLATE)}"


RENDER_VERSION = _version()


def describe(ch: Character, group: bool, partial: bool = False) -> str:
    v = ch.visual
    bits = [ch.name, v.species]
    if v.costume:
        bits.append(v.costume)
    if v.colors:
        bits.append(", ".join(f"{c.part} {c.color}" for c in v.colors[:4]))
    text = "; ".join(b.strip().rstrip(".") for b in bits if b)
    if group:
        text += " (a group: count the whole group once; its members are not extra people)"
    if partial:
        text += " (only part of them may show, e.g. a hand or wrist: count that as once)"
    return text


def finished_panel(art: Image.Image, window, layout: PanelLayout, letters: list[Letter]
                   ) -> bytes:
    """The panel as the reader will see it (art crop + our letters), for the verify call."""
    k = min(1.0, VERIFY_MAX_SIDE / max(layout.width, layout.height))
    size = (round(layout.width * k), round(layout.height * k))
    im = art.convert("RGB").crop(tuple(round(v) for v in window)).resize(size, Image.LANCZOS)
    shapes.draw(im, letters, k=k)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def render_panel(ctx: Context, pid: str) -> Output:
    from .generative import PanelRequest
    st = ctx.store
    imaging, vision = ctx.require_imaging(), ctx.require_vision()
    req = yamlio.read_model(st.panel_request_path(pid), PanelRequest)
    layout = load_layout(ctx, pid)
    panel = next(p for p in st.shotlist().panels if p.id == pid)
    dialogue = st.dialogue() if st.path(Dialogue).exists() else None
    props = st.props()
    sp = speech(panel, dialogue, props)
    rect = Rect(layout.width, layout.height)
    groups = {m.id for m in st.cast().members if m.is_group}
    cast = [c.character for c in panel.characters]
    partial = {c.character for c in panel.characters if c.visible == "partial"}
    entries = [CastEntry(c, describe(st.character(c), c in groups, c in partial)) for c in cast
               if st.path(Character, c).exists()]
    screen = _screen_context(ctx, panel, req)
    group_sizes = {c: n for c in cast if c in groups and st.path(Character, c).exists()
                   and (n := stated_group_size(st.character(c)))}
    devices = []
    if sp.conversation:
        for p in sp.conversation.participants:
            prop = next((x for x in props.props if x.id == p.via), None)
            if p.voice == "device" and prop and any(u.speaker == p.id for u in sp.utterances):
                devices.append(CastEntry(prop.id, f"{prop.name}: {prop.description}"))
    who = {c.id: c.description.split(";")[0] for c in entries}
    lines = [Line(" ".join(u.text.split()[:6]),
                  who.get(u.speaker, u.speaker.replace("-", " "))
                  + (" (its device)" if u.source == "device" else "")
                  + (" (off-panel)" if u.source == "off-panel" else ""))
             for u in sp.utterances]
    link_groups = [[" ".join(L.text.split()[:6]) for L in c]
                   for c in chains(layout.letters) if len(c) > 1]
    lettered = Image.open(st.blocking_dir(pid) / "lettered.png")
    images = [ctx.project.root / p for p in req.images]
    remove = _render(REMOVE_TEMPLATE)
    usage = Usage()
    model_ref = req.model

    # Takes: roll r's attempts are numbered r*3+1 … r*3+3, so a re-roll never overwrites an
    # earlier take, and roll 0 keeps the salts (and cache hits) it always had.
    digest = request_digest(req, images)
    prev = previous_check(ctx, pid)
    forced = ctx.forced("panel-render", f"panel-render:{pid}")
    roll, earlier = 0, []
    if prev is not None:
        new_roll = forced or (prev.request is not None and prev.request != digest)
        roll = prev.roll + 1 if new_roll else prev.roll
        earlier = [*prev.earlier, *prev.attempts] if new_roll else list(prev.earlier)
    attempts: list[Attempt] = []
    screen_fails = 0  # a wrong screen earns one re-roll, not three (Phase 4)

    def generate(a: Attempt, *args, **kw):
        """A refusal (content policy; not billed) is asked again, not counted as an attempt."""
        for k in range(REFUSAL_RETRIES + 1):
            try:
                return imaging.generate(*args, **kw)
            except SpendCapReached:
                raise
            except Exception as e:  # noqa: BLE001
                if not refused(e) or k == REFUSAL_RETRIES:
                    raise
                a.notes.append(f"provider refused the request ({kw.get('stage')}); asked again")

    for i in range(1, MAX_ATTEMPTS + 1):
        n = roll * MAX_ATTEMPTS + i
        a = Attempt(n=n)
        attempts.append(a)
        try:
            raw = generate(a, req.model, req.args, images,
                           out=st.panel_take_path(pid, n, raw=True), stage="panel-render",
                           salt=None if n == 1 else f"attempt-{n}")
            usage += Usage() if raw.cached else raw.usage
            model_ref = raw.model
            raw_file = raw.files[0]
            a.render = ctx.project.rel(raw_file)
            clean_file = raw_file
            if layout.has_lettering:
                clean = generate(
                    a, req.model, {"prompt": remove, "image_size": req.args["image_size"],
                                   "num_images": 1}, [raw_file], out=st.panel_take_path(pid, n),
                    stage="panel-remove")
                usage += Usage() if clean.cached else clean.usage
                clean_file = clean.files[0]
            a.clean = ctx.project.rel(clean_file)
        except SpendCapReached:
            raise  # stop cleanly: no check is written, so the next run picks up here
        except Exception as e:  # noqa: BLE001 — a failed request (or repeated refusal)
            a.error = f"{type(e).__name__}: {e}"[:300]
            a.problems = ["render failed"]
            continue
        spent = [Usage()]
        _check(a, vision, layout, sp, rect, cast, groups, entries, devices, lines, link_groups,
               lettered, ctx.project.root / a.render, ctx.project.root / a.clean, spent,
               group_sizes, partial=partial, screen=screen,
               object_shot=str(panel.shot) in ("insert", "extreme-close-up"),
               screen_out=st.panel_take_path(pid, n).with_name(f"{pid}-{n}-screen"))
        if a.screen:
            a.screen = ctx.project.rel(Path(a.screen))
        usage += spent[0]
        if a.passed:
            break
        if any(x.startswith("screen") for x in a.problems):
            screen_fails += 1
            if screen_fails >= 2:
                a.notes.append("screen wrong twice: flagged rather than re-rolled again")
                break

    done = [a for a in attempts if a.clean and a.window]
    if not done:
        raise RuntimeError(f"{pid}: every render attempt failed: "
                           + "; ".join(a.error or "?" for a in attempts))
    passed = [a for a in done if a.passed]
    chosen = passed[0] if passed else min(done, key=lambda a: (len(a.problems), a.n))
    note = None
    if not passed:
        note = (f"flagged after {len(attempts)} render(s); take {chosen.n} is shown, with: "
                + "; ".join(chosen.problems))
    check = PanelCheck(panel=pid, status="pass" if passed else "flagged", chosen=chosen.n,
                       art=chosen.screen or chosen.clean, window=chosen.window, width=layout.width,
                       height=layout.height, letters=chosen.letters, note=note,
                       attempts=attempts, roll=roll, request=digest, earlier=earlier)
    return Output(check, model_ref, usage, take=chosen.screen or chosen.clean)


def request_digest(req, images) -> str:
    """What the takes were drawn from: model, args and input image content (not paths)."""
    import hashlib
    import json
    h = hashlib.sha256(json.dumps({"model": req.model, "args": req.args},
                                  sort_keys=True).encode())
    for p in images:
        h.update(hashlib.sha256(p.read_bytes()).digest() if p.exists() else b"missing")
    return "sha256:" + h.hexdigest()[:32]


def previous_check(ctx: Context, pid: str) -> PanelCheck | None:
    path = ctx.store.panel_check_path(pid)
    if not path.exists():
        return None
    try:
        return yamlio.read_model(path, PanelCheck)
    except Exception:  # noqa: BLE001 — an unreadable check is simply not history
        return None


def refused(e: BaseException) -> bool:
    """A provider's content-policy refusal: not billed, and the same request often passes."""
    text = f"{type(e).__name__} {e}".lower()
    return any(k in text for k in ("content_policy", "content policy", "policy_violation",
                                   "safety checker", "nsfw"))


def pick_take(ctx: Context, pid: str, n: int) -> PanelCheck:
    """Make take `n` (this roll's or an earlier one's) the panel's chosen take: free, no
    render. The panel's status follows that take's own checks."""
    chk = previous_check(ctx, pid)
    if chk is None:
        raise ValueError(f"{pid} has no render yet")
    a = chk.take(n)
    if a is None or not (a.clean and a.window):
        have = sorted(t.n for t in [*chk.attempts, *chk.earlier] if t.clean and t.window)
        raise ValueError(f"{pid} has no usable take {n} (takes: {have})")
    return chk.model_copy(update={
        "status": "pass" if a.passed else "flagged", "chosen": a.n, "art": a.screen or a.clean,
        "window": a.window, "letters": a.letters, "picked": True,
        "note": None if a.passed else (f"take {a.n} picked by the author, with: "
                                       + "; ".join(a.problems))})


def _screen_context(ctx: Context, panel, req):
    """What the loop needs about the panel's product screen (Phase 4), or None."""
    from ..models import SubjectProduct
    from ..product_ui import screen_plan, screens_by_id, spec_for_verify
    if req.screen is None or not ctx.store.path(SubjectProduct).exists():
        return None
    product = ctx.store.product()
    plan = screen_plan(panel, product, ctx.store.props())
    if plan is None:
        return None
    sc = screens_by_id(product)[plan.screen]
    ref = ctx.project.root / sc.reference_image if sc.reference_image else None
    return {"screen": sc, "plan": plan, "product": product, "glass": req.screen.glass,
            "spec": spec_for_verify(panel, sc, plan),
            "image": lambda w, h: _screen_raster(ctx, sc, w, h, ref)}


def _screen_raster(ctx: Context, sc, w: int, h: int, ref):
    from ..render.compose import fallback_style
    from ..render.screens import screen_image
    from ..render.theme import Theme
    st = ctx.store
    art = st.art()
    style = st.style() if (st.look_dir / "style.yaml").exists() else fallback_style(art)
    return screen_image(sc, w, h, Theme(style, art, st.cinematography()), ref)


def _check(a: Attempt, vision, layout: PanelLayout, sp, rect: Rect, cast, groups, entries,
           devices, lines, link_groups, lettered: Image.Image, raw_file, clean_file,
           usage_box: list[Usage], group_sizes: dict[str, tuple[int, int]] | None = None,
           *, partial: set[str] = frozenset(), screen: dict | None = None,
           object_shot: bool = False, screen_out=None) -> None:
    raw_im, clean_im = Image.open(raw_file), Image.open(clean_file)
    win, score = register(lettered, raw_im, rect.w / rect.h)
    sx, sy = clean_im.width / raw_im.width, clean_im.height / raw_im.height
    win = [round(win[0] * sx, 2), round(win[1] * sy, 2), round(win[2] * sx, 2),
           round(win[3] * sy, 2)]
    frame = inset_frame(clean_im)  # the model's own white margin + border: crop inside it
    fitted = fit_window(win, frame, rect.w / rect.h)
    if fitted != win:
        a.notes.append(f"kept the crop inside the model's own inset frame {list(frame)}")
        win = fitted
    a.window, a.registration = win, score
    clean_bytes = clean_file.read_bytes()  # vision-faces reads the take as drawn
    glass_px, screen_probs = None, []
    if screen is not None and screen["plan"].mode == "composite":
        # the exact screen, filled into the screen shape the model kept blank (Phase 4)
        from ..product_ui import composite_screen
        art_im, found, note = composite_screen(clean_im, win, rect, screen["glass"],
                                                screen["image"])
        a.notes.append(note)
        if found is None:
            screen_probs.append("screen: the model didn't keep the screen blank (no key "
                                "color); the screen was placed where planned")
        else:
            glass_px = to_panel(found, win, clean_im.size, rect)
        out = screen_out.with_suffix(clean_file.suffix)
        buf = io.BytesIO()
        fmt = "JPEG" if clean_file.suffix.lower() in (".jpg", ".jpeg") else "PNG"
        art_im.save(buf, format=fmt, **({"quality": 95} if fmt == "JPEG" else {}))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(buf.getvalue())
        a.screen = str(out)  # made project-relative by the caller
        clean_im = art_im
    plan = {f.who: f for f in layout.faces if not f.stand_in}

    def detect(second=()):
        regs, u = vision.faces(clean_bytes, entries, devices, list(second))
        usage_box[0] += u
        return regs

    def faces_of(regs) -> dict[str, tuple]:
        out: dict[str, tuple] = {}
        for r in regs:
            if r.kind != "face" or r.who not in cast or r.who in groups:
                continue  # crowds: vision judges them; a member's face isn't a cast face
            b = to_panel((r.x_min, r.y_min, r.x_max, r.y_max), win, clean_im.size, rect)
            if not (0 <= (b[0] + b[2]) / 2 <= rect.w and 0 <= (b[1] + b[3]) / 2 <= rect.h):
                continue  # centered outside the panel: not a face the reader sees
            out[r.who] = nearer_plan(out[r.who], b, plan.get(r.who)) if r.who in out else b
        return out

    regs = detect()
    faces = faces_of(regs)
    # an insert's figures are the model's to stage (the shot list frames the object)
    far = [] if object_shot else far_from_plan(faces, layout.faces, rect)
    if far:  # ask again once; per face, the detection nearer the plan wins
        regs2 = detect(far)
        again = faces_of(regs2)
        agreed = []
        for w in far:
            if w in again:
                if consistent(faces[w], again[w], rect):
                    agreed.append(w)  # two looks agree: the art drifted, the box is right
                faces[w] = nearer_plan(faces[w], again[w], plan.get(w))
        regs = regs + [r for r in regs2 if r.kind != "face"]
        far = [w for w in far_from_plan(faces, layout.faces, rect) if w not in agreed]
        a.notes.append("face detection asked twice (far from plan)"
                       + (f"; consistent for {', '.join(agreed)}: drawn away from the plan"
                          if agreed else ""))
    screens = [to_panel((r.x_min, r.y_min, r.x_max, r.y_max), win, clean_im.size, rect)
               for r in regs if r.kind == "screen"]
    if glass_px is not None:
        screens.append(glass_px)
    devs = {r.who: to_panel((r.x_min, r.y_min, r.x_max, r.y_max), win, clean_im.size, rect)
            for r in regs if r.kind == "device"}
    any_faces = [to_panel((r.x_min, r.y_min, r.x_max, r.y_max), win, clean_im.size, rect)
                 for r in regs if r.kind == "face"]
    crowds: dict[str, list] = {}  # a group's member faces as drawn: its lines' tails aim there
    for r in regs:
        if r.kind == "face" and r.who in groups:
            crowds.setdefault(r.who, []).append(
                to_panel((r.x_min, r.y_min, r.x_max, r.y_max), win, clean_im.size, rect))
    a.faces = {w: [round(v, 1) for v in b] for w, b in faces.items()}

    def fit(base):
        return _letters(base, sp, rect, faces, devs if devices else None, screens, any_faces,
                        crowds)

    letters = fit(layout.letters)
    cover = face_cover(letters, faces, rect)
    if covered_faces(cover):
        res = nudge(letters, faces, screens, rect)
        if res is None:
            a.notes.append("no balloon move clears the drawn faces")
        else:
            letters = fit(res[0])
            cover2 = face_cover(letters, faces, rect)
            a.notes.append(f"moved {', '.join(res[1]['ids'])} by ({res[1]['dx']}, "
                           f"{res[1]['dy']}) px: face cover {cover} → {cover2}")
            cover = cover2
    a.face_cover = cover
    a.letters = letters
    sfx_moves = [L.moved for L in letters if L.kind == "sfx" and L.moved]
    if sfx_moves:
        a.notes.append(f"sound effects moved off the art: {sfx_moves}")

    probs: list[str] = []
    if cast or letters or screen is not None:
        img = finished_panel(clean_im, win, layout, letters)
        if screen is not None:  # the same call reads the screen (Phase 4, E17b v7)
            verdict, u = vision.verify(img, entries, lines, link_groups,
                                       screen=screen["spec"])
        else:
            verdict, u = vision.verify(img, entries, lines, link_groups)
        usage_box[0] += u
        a.vision = verdict.model_dump()
        probs = problems(verdict, [c.id for c in entries], cover, partial)
        if screen is not None:
            from ..product_ui import compare_screen
            reading = compare_screen(getattr(verdict, "screen_text", []), screen["screen"],
                                     screen["product"], legible=screen["plan"].legible,
                                     wrong=getattr(verdict, "screen_text_wrong", []),
                                     read_legible=getattr(verdict, "screen_legible", None),
                                     exact=glass_px is not None,
                                     hidden=getattr(verdict, "screen_text_hidden", []))
            probs += reading.problems
            a.notes += reading.notes
        for x in verdict.characters:  # crowds grow (Phase 1): flag a big overshoot, don't fail
            want = (group_sizes or {}).get(x.who)
            if x.who in groups and x.members:
                a.group_counts[x.who] = x.members
                if want and x.members > crowd_limit(want):
                    a.warnings.append(f"{x.who}: about {x.members} drawn, "
                                      f"{want[0] if want[0] == want[1] else f'{want[0]}–{want[1]}'}"
                                      f" asked")
    probs += screen_probs
    if screen is not None and screen["plan"].legible:
        # a screen that must be read is staged inside the frame: one the frame cuts a little
        # still reads (a composite's words are laid out in its visible part; a drawn one's
        # cut words fail the reading), one the frame cuts heavily is a staging failure
        main = glass_px if glass_px is not None else max(
            screens, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), default=None)
        cut = edges_cut(main, rect) if main is not None else []
        if cut:
            seen = visible_share(main, rect)
            where = f"the panel's {' and '.join(cut)} edge"
            grown = (size_vs_plan(glass_px, screen.get("glass"), rect)
                     if glass_px is not None else None)
            if grown is not None and grown >= OVERSIZE:
                probs.append(f"staging: the screen is drawn at {grown:.0%} of its planned "
                             f"size and runs into {where}")
            elif seen < MIN_VISIBLE:
                probs.append(f"staging: the screen runs off {where} ({seen:.0%} of it "
                             f"in the panel)")
            else:
                a.notes.append(f"the screen touches {where} ({seen:.0%} of it in the panel)")
    probs += [f"{w}: face far from the plan" for w in far]
    if sides_swapped(sp, faces):
        probs.append("the art swapped the conversation's sides")
    a.problems = probs
    a.passed = not probs


EDGE_PANEL = 0.01  # a screen this close to the panel's edge (panel share) runs off it…
EDGE_GLASS = 0.06  # …plus this share of the screen's own size (its bezel would be cut)


MIN_VISIBLE = 0.8  # a legible screen keeps at least this share of itself inside the panel


OVERSIZE = 1.4  # a screen drawn this much bigger (bounding-box area) than planned, that the
#                frame cuts, is a staging failure (1.3 failed a hand-held phone at 132%)


def size_vs_plan(box, glass, rect: Rect) -> float | None:
    """A drawn screen's area (panel px) over its planned glass's (panel share), or None."""
    if not glass:
        return None
    planned = (glass[2] - glass[0]) * rect.w * (glass[3] - glass[1]) * rect.h
    if planned <= 0:
        return None
    return (box[2] - box[0]) * (box[3] - box[1]) / planned


def visible_share(box, rect: Rect) -> float:
    x0, y0, x1, y1 = box
    area = max(1e-9, (x1 - x0) * (y1 - y0))
    w = max(0.0, min(x1, rect.w) - max(x0, 0.0))
    h = max(0.0, min(y1, rect.h) - max(y0, 0.0))
    return w * h / area


def edges_cut(box, rect: Rect) -> list[str]:
    """The panel edges a screen box (panel px) touches or crosses: the device is cut by the
    frame, so its words may be too (a staging failure, re-rolled like any other)."""
    x0, y0, x1, y1 = box
    m = EDGE_GLASS * min(x1 - x0, y1 - y0)
    mx, my = EDGE_PANEL * rect.w + m, EDGE_PANEL * rect.h + m
    return [e for e, hit in (("left", x0 < mx), ("top", y0 < my), ("right", x1 > rect.w - mx),
                             ("bottom", y1 > rect.h - my)) if hit]


def crowd_limit(want: tuple[int, int]) -> int:
    """A group drawn larger than this is a large overshoot of the stated size."""
    return round(want[1] * 1.5) + 1


def _letters(letters, sp, rect, faces, devs, screens, any_faces, crowds=None) -> list[Letter]:
    out = aim_tails(letters, sp, rect, faces, devs, crowds)
    keep = [("screen", s) for s in screens] + [("face", f) for f in any_faces] \
        + [("face", f) for f in faces.values()] + [("tail", t) for t in tail_boxes(out)]
    taken = [L.box for L in out if L.kind in ("balloon", "caption")]
    taken += [(x - r, y - r, x + r, y + r) for L in out if L.surrogate
              for x, y, r in [L.surrogate]]
    out = [clear_sfx(L, rect, keep, taken) if L.kind == "sfx" else L for L in out]
    return [_round_letter(L) for L in out]


def _round_letter(L: Letter) -> Letter:
    def r(v):
        return [round(float(x), 2) + 0.0 for x in v] if v is not None else None
    return L.model_copy(update={"box": r(L.box), "tail_to": r(L.tail_to),
                                "surrogate": r(L.surrogate)})

