"""The image-prompt compiler: structured intermediates → image-model prompts.

Prompts are compiled, never hand-written: every phrase traces to a field of the
shot list, composition, blocking, cast, set or art pack, and the rules that turn
fields into phrases are code (ported from `creativity-spike/compile.py` and E16's
prompt v2). The wording lives in Jinja templates (`prompts/panel-render/`,
`prompts/character-sheet/`); this module only decides what fills them, so the
same intermediates always compile to the same bytes.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from functools import lru_cache

from ruamel.yaml import YAML

from .models import ArtPack, Character, Panel, Set
from .models.composition import PanelComposition
from .models.scenery import Prop
from .models.shotlist import Shot, TextKind
from .prompting import PROMPTS_DIR, _env

PANEL_TEMPLATE = "panel-render/prompt.md.j2"


def yaml_load(text: str):
    return YAML(typ="safe").load(text)

SHEET_TEMPLATE = "character-sheet/prompt.md.j2"

SHOT = {
    Shot.ESTABLISHING: "wide establishing shot",
    Shot.WIDE: "wide shot, full figures",
    Shot.MEDIUM: "medium shot, waist up",
    Shot.OVER_THE_SHOULDER: "over-the-shoulder shot",
    Shot.CLOSE_UP: "close-up",
    Shot.EXTREME_CLOSE_UP: "extreme close-up",
    Shot.INSERT: "insert shot of the object filling the frame",
}
ANGLE = {"eye-level": "", "high": "seen from a high angle looking down",
         "low": "seen from a low angle looking up", "dutch": "tilted camera"}

# Backgrounds (less detail the tighter the shot, always naming the set) are art-pack data:
# `generative.backgrounds` (models/direction.py has the defaults).
EXPRESSIONS_FILE = "panel-render/expressions.yaml"
TIGHT = {Shot.CLOSE_UP, Shot.EXTREME_CLOSE_UP}
OBJECT_SHOTS = {Shot.INSERT, Shot.EXTREME_CLOSE_UP}  # E17: an ECU of hands is not "chest up"
HAND_WORDS = ("touch", "hold", "point", "phone", "typ", "earpiece", "wave", "thumb", "watch",
              "wrist", "tap", "grab")
COUNT_WORDS = {1: "one character", 2: "two characters", 3: "three characters",
               4: "four characters", 5: "five characters"}
PLACEHOLDER = {"seat": "something to sit on", "backrest": "something to lean against",
               "surface": "a desk or counter", "vehicle": "the vehicle"}
# A placeholder box is named from the set's own landmarks when one fits its role.
PLACEHOLDER_WORDS = {
    "seat": ("bench", "chair", "stool", "log", "stump", "rock", "boulder", "sofa", "couch",
             "seat", "step", "crate", "wall", "ledge"),
    "backrest": ("tree", "oak", "trunk", "rock", "boulder", "wall", "fence", "post", "stump",
                 "log", "sofa", "couch", "chair", "bench", "pillar", "column", "door"),
}
NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}


def template_digest(name: str) -> str:
    """Short digest of a prompt template: part of a stage's version, so editing the
    wording re-renders what it produced."""
    return hashlib.sha256((PROMPTS_DIR / name).read_bytes()).hexdigest()[:8]


def request_digest_inputs() -> str:
    """Digest of everything besides the templates that shapes a compiled panel prompt."""
    return template_digest(EXPRESSIONS_FILE)


def _render(name: str, **ctx) -> str:
    return " ".join(_env.get_template(name).render(**ctx).split())


def _words(slug: str) -> str:
    return slug.replace("-", " ").strip()


def _style(art: ArtPack) -> str:
    p = art.image_preamble()
    return p[0].lower() + p[1:] if p else p


def _sentence(text: str) -> str:
    return " ".join(text.split()).rstrip(".")


@dataclass(frozen=True)
class CompiledPrompt:
    prompt: str
    parts: dict[str, object] = field(default_factory=dict)


# --- character sheets --------------------------------------------------------------------


def sheet_prompt(character: Character, art: ArtPack, *, group: bool = False) -> CompiledPrompt:
    v = character.visual
    colors = "; ".join(f"{c.part}: {c.color}" for c in v.colors)
    who = " ".join(x for x in (
        f"{v.species}.", _sentence(v.silhouette) + ".", _sentence(v.proportions) + ".",
        f"Costume: {_sentence(v.costume)}." if v.costume else "",
        f"Colors: {colors}." if colors else "",
        f"Distinguishing features: {'; '.join(_sentence(f) for f in v.distinguishing_features)}."
        if v.distinguishing_features else "",
        f"Accessories: {'; '.join(_sentence(a) for a in v.accessories)}." if v.accessories else "",
    ) if x)
    exprs = ", ".join(_words(e) for e in character.expressions[:4]) or "neutral, happy, surprised, sad"
    size = stated_group_size(character) if group else None
    parts = {"style": _style(art), "expressions": exprs, "label": character.name,
             "who": who, "group": group, "members": _size_words(size) if size else "",
             "species": _sentence(v.species)}
    return CompiledPrompt(_render(SHEET_TEMPLATE, **parts), parts)


# --- groups, expressions, placeholders ----------------------------------------------------


GROUP_NOUNS = r"(?:animals?|members?|people|persons|figures|heads|faces|onlookers|creatures|" \
    r"critters|kids|children|friends|villagers|workers|fans|spectators|birds|mice)"


def stated_group_size(character: Character) -> tuple[int, int] | None:
    """How many members a group has, as its character file states it ("a row of five to six
    small animal heads" → (5, 6), "group of five" → (5, 5)); else the count of a listed
    species ("a squirrel, a mouse and a fox" → 3). Sizes ("2 heads tall") don't count.
    None when nothing says. (Phase 1: "five onlookers" came back ~12.)"""
    v = character.visual
    num = r"(\d+|" + "|".join(NUMBER_WORDS) + r")"
    rng = num + r"(?:\s*(?:to|or|-|–)\s*" + num + r")?"
    patterns = (r"\b(?:group|crowd|row|cluster|band|line|gaggle|bunch|pack|team) of " + rng
                + r"\b",
                r"\b" + rng + r"\s+(?:[a-z-]+\s+){0,3}?" + GROUP_NOUNS + r"\b(?!\s+(?:tall|high|wide))")
    for text in (v.species, v.silhouette, v.proportions):
        for pat in patterns:
            m = re.search(pat, text.lower())
            if m:
                lo = _num(m.group(1))
                hi = _num(m.group(2)) if m.group(2) else lo
                if 2 <= lo <= hi <= 40:
                    return lo, hi
    if ":" in v.species:
        items = [x for x in re.split(r",|\band\b", v.species.split(":", 1)[1]) if x.strip()]
        if len(items) >= 2:
            return len(items), len(items)
    return None


def _num(word: str) -> int:
    return int(word) if word.isdigit() else NUMBER_WORDS[word]


def _size_words(size: tuple[int, int]) -> str:
    lo, hi = size
    w = {v: k for k, v in NUMBER_WORDS.items()}
    a, b = w.get(lo, str(lo)), w.get(hi, str(hi))
    return f"exactly {a}" if lo == hi else f"{a} to {b}"


@lru_cache(maxsize=1)
def _expressions() -> dict:
    return yaml_load((PROMPTS_DIR / EXPRESSIONS_FILE).read_text("utf-8"))["expressions"]


def expression_entry(slug: str) -> tuple[str, dict] | None:
    """The vocabulary entry a free-text expression slug maps to (longest keyword wins)."""
    slug = (slug or "").strip().lower()
    table = _expressions()
    if slug in table:
        return slug, table[slug]
    tokens = [t for t in slug.replace("_", "-").split("-") if t]
    best = None
    for name, e in table.items():
        for kw in e.get("keywords", []):
            hit = kw in slug if "-" in kw else any(t.startswith(kw) for t in tokens)
            if hit and (best is None or len(kw) > best[0]):
                best = (len(kw), name, e)
    return (best[1], best[2]) if best else None


def expression_phrase(slug: str) -> str:
    """'smug' → 'smug expression (half-lidded eyes, …)': the face spelled out."""
    words = _words(slug)
    hit = expression_entry(slug)
    if hit is None:
        return f"{words} expression"
    return f"{words} expression ({hit[1]['face']})"


def placeholder_name(role: str, set_: Set | None) -> str:
    """A blocking box's role named from the set's landmarks when one fits ('backrest' in the
    nap-tree set → 'the big shady oak beside the path'); else a generic phrase."""
    landmarks = set_.landmarks if set_ else []
    for w in PLACEHOLDER_WORDS.get(role, ()):  # the role's words in order of fit
        for lm in landmarks:
            if re.search(r"\b" + w, lm.lower()):
                return lm.strip().rstrip(".")
    return PLACEHOLDER.get(role, role)


def background_phrase(art: ArtPack, shot: Shot, set_name: str) -> str:
    table = art.generative.backgrounds
    rule = table.get(str(shot)) or table.get("medium") or "{set}"
    return rule.format(set=set_name, tone=art.generative.background_tone)


# --- panels ------------------------------------------------------------------------------


def _short_species(c: Character) -> str | None:
    s = c.visual.species.strip().lower()
    return s if len(s.split()) <= 2 and s not in c.name.lower() else None


def _pose_phrase(shot: Shot, pose: str) -> str:
    words = _words(pose)
    if shot in TIGHT and shot not in OBJECT_SHOTS:
        # A whole-body pose in a close-up draws a second figure (E16).
        if any(k in words for k in HAND_WORDS):
            return f"seen from the chest up, {words}"
        return "seen from the chest up"
    return words


def count_phrase(names: list[str], groups: list[str]) -> str:
    """`groups` may carry their size: 'Meadow Onlookers (five to six of them)'."""
    if not names and not groups:
        return "There are no characters in this panel."
    n = len(names)
    s = ""
    if n:
        word = COUNT_WORDS.get(n, f"{n} characters")
        s = f"There {'is' if n == 1 else 'are'} exactly {word} in this panel: " \
            + " and ".join(names) + (", each drawn once" if n > 1 else "")
        if groups:
            s += ", plus " + " and ".join(groups) + " as a group"
    else:
        s = "The only characters in this panel are " + " and ".join(groups) + ", as a group"
    return s + ". Nobody else: no passers-by, no second copy of anyone."


def headroom_phrase(comp: PanelComposition | None) -> str:
    """Where our lettering will go, described as quiet background (never as balloons)."""
    if comp is None:
        return ""
    keep = {TextKind.SPEECH, TextKind.THOUGHT, TextKind.WHISPER, TextKind.SHOUT,
            TextKind.CAPTION, TextKind.DEVICE}
    boxes = [lp.box for lp in comp.letters if lp.kind in keep]
    if not boxes:
        return ""
    x0 = max(0.0, min(b.x for b in boxes))
    y0 = max(0.0, min(b.y for b in boxes))
    x1 = min(1.0, max(b.x + b.w for b in boxes))
    y1 = min(1.0, max(b.y + b.h for b in boxes))
    if y0 < 0.2 and y1 <= 0.55:
        pct = int(math.ceil(y1 * 20) * 5)
        return (f"The top {pct}% of the frame is plain empty background with no heads, faces "
                f"or important detail.")
    vert = "upper" if (y0 + y1) / 2 < 0.5 else "lower"
    horiz = "left" if (x0 + x1) / 2 < 0.4 else "right" if (x0 + x1) / 2 > 0.6 else "middle"
    return (f"Keep the {vert} {horiz} part of the frame plain empty background with no heads, "
            f"faces or important detail.")


def panel_prompt(panel: Panel, *, characters: dict[str, Character], art: ArtPack,
                 set_: Set | None, props: dict[str, Prop], comp: PanelComposition | None,
                 groups: set[str], ref_index: dict[str, int],
                 placeholders: list[str] = (), screens: bool = False,
                 lettered: bool = False, screen=None,
                 style_ref: int | None = None,
                 device_box: list[float] | None = None) -> CompiledPrompt:
    """`ref_index`: character id → 1-based image number of their sheet (image 1 is the clay).
    `screen`: (Screen, ScreenPlan) of the panel's product screen (Phase 4): only its on-screen
    words reach the prompt, or, for a composite, a blank key-color screen. `placeholders`:
    the blocking's boxes as roles, or (role, set furniture name) pairs (Phase 6).
    `style_ref`: the image number of a style reference (a character-less object panel: a
    crop of a painted panel of the same set); the object then sits in its set, drawn to the
    frame's edges, rather than on the shot's plain wash. `device_box`: a composite screen
    device's planned body [x0, y0, x1, y1] (panel share); with a style reference, the prompt
    states that size, since a reference cropped close otherwise draws the device too big."""
    from .blocking.plan import shoulder_of
    from .product_ui import screen_ui
    shoulder = shoulder_of(panel, groups)
    shot = Shot(panel.shot)
    set_name = set_.name if set_ else _words(panel.set)
    figures, names, group_names = [], [], []
    for c in panel.characters:
        ch = characters.get(c.character)
        if ch is None:
            continue
        name = ch.name
        is_group = c.character in groups
        size = stated_group_size(ch) if is_group else None
        (group_names if is_group else names).append(
            f"{name} ({_size_words(size)} of them, no more)" if size else name)
        ref = (f"the group of characters from image {ref_index[c.character]}" if is_group else
               f"the character from image {ref_index[c.character]}")
        species = _short_species(ch)
        who = f"{name} ({species})" if species and not is_group else name
        verb = "are" if is_group else "is"
        if c.visible == "partial":
            bits = [f"only part of {name} is visible, as framed in image 1",
                    expression_phrase(c.expression) if c.expression else ""]
        else:
            bits = [_pose_phrase(shot, c.pose), expression_phrase(c.expression)]
            if c.character == shoulder:  # over-the-shoulder (Phase 6)
                bits.insert(0, "seen from behind in the near foreground, back to the viewer")
            if c.action:
                bits.append(c.action[0].lower() + _sentence(c.action)[1:])
        figures.append(f"{who} {verb} {ref}: " + ", ".join(b for b in bits if b))
    held = []
    for pp in panel.props:
        prop = props.get(pp.prop)
        if prop is None:
            continue
        holder = characters.get(pp.held_by) if pp.held_by else None
        held.append(f"{prop.name} ({holder.name}'s)" if holder else prop.name)
    sized = bool(style_ref and device_box and screen)
    shot_name = "insert shot of the object" if sized and shot == Shot.INSERT else None
    shot_words = ", ".join(x for x in (shot_name or SHOT.get(shot, _words(panel.shot)),
                                       ANGLE.get(str(panel.angle), "")) if x)
    parts = {
        "style": _style(art),
        "shot": shot_words[0].upper() + shot_words[1:],
        "set_name": set_name,
        "description": _description(panel.description, screen),
        "foreground": _sentence(panel.foreground) if panel.foreground else "",
        "figures": figures,
        "count": count_phrase(names, group_names),
        "props": ("Props: " + ", ".join(held)) if held else "",
        "screens": (screen_ui(*screen, holder=_holder(screen[1], characters), sized=sized)
                    if screen else
                    "Device screens show a simple, clean app interface." if screens else ""),
        "screen_mode": screen[1].mode if screen else "",
        "placeholders": " and ".join(dict.fromkeys(
            (p[1] or placeholder_name(p[0], set_)) if isinstance(p, tuple)
            else placeholder_name(p, set_) for p in placeholders)),
        "background": background_phrase(art, Shot.WIDE if style_ref else shot, set_name),
        "style_ref": style_ref or 0,
        "environment": (_environment(panel, props, screen, set_name,
                                     device_box if sized else None) if style_ref else ""),
        "light": _sentence(panel.light) if panel.light else "soft daylight",
        "headroom": headroom_phrase(comp),
        "lettered": lettered,
    }
    return CompiledPrompt(_render(PANEL_TEMPLATE, **parts), parts)


def _description(text: str, screen) -> str:
    from .product_ui import composite_description, strip_ids
    if screen is None:
        return _sentence(text) + "."
    if screen[1].mode == "composite":  # the model keeps the screen blank: no screen words
        return _sentence(composite_description(text)) + "."
    return _sentence(strip_ids(text)) + "."


def _holder(plan, characters: dict[str, Character]) -> str | None:
    ch = characters.get(plan.held_by) if plan.held_by else None
    return ch.name if ch else None


def _environment(panel: Panel, props: dict[str, Prop], screen, set_name: str,
                 device_box: list[float] | None = None) -> str:
    """Where a character-less panel's object sits: in its set, never floating; and, with
    its planned box, at the size image 1 gives it, clear of the frame's edges."""
    if screen is not None:
        thing = screen[1].device
    else:
        named = [props[pp.prop].name for pp in panel.props if pp.prop in props]
        thing = named[0] if named else "subject"
    size = ""
    if device_box:
        size = (f" {size_phrase(device_box)}"
                f" Draw it no bigger than in image 1, so the frame never cuts it.")
    return (f"The {thing} is part of {set_name}: draw the setting around and behind it all "
            f"the way to every edge of the frame, so it never floats on a blank or plain "
            f"background.{size}")


def _pct(v: float) -> int:
    return max(5, min(100, int(round(v * 20)) * 5))


def size_phrase(box: list[float]) -> str:
    """An object's planned size and its margins, from its box (panel share)."""
    x0, y0, x1, y1 = (max(0.0, min(1.0, v)) for v in box)
    edges = [e for e, m in (("left", x0), ("top", y0), ("right", 1 - x1), ("bottom", 1 - y1))
             if m >= 0.02]
    clear = (f", with the setting showing between it and the frame's {_and(edges)} "
             f"{'edge' if len(edges) == 1 else 'edges'}") if edges else ""
    return (f"It is the size and shape of the dark device in image 1: about {_pct(x1 - x0)}% "
            f"of the frame's width and {_pct(y1 - y0)}% of its height{clear}.")


def _and(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]
