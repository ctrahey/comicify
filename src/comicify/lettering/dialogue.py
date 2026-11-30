"""Derive the dialogue intermediate from the shot list (code, deterministic). See
`models/dialogue.py` for what each field means; ported from `exp_dialogue.build_dialogue`
with E17's rule that `source` follows the shot list."""

from __future__ import annotations

from ..models import Comic, Composition, Props, ShotList, Story
from ..models.dialogue import (
    Conversation, Dialogue, Participant, Source, Turn, Utterance, Voice,
)
from ..models.shotlist import Panel, TextElement, TextKind

LINE_KINDS = {TextKind.SPEECH, TextKind.THOUGHT, TextKind.WHISPER, TextKind.SHOUT,
              TextKind.DEVICE}


def reading_order(shotlist: ShotList, comic: Comic | None) -> list[Panel]:
    """Panels in the order a reader meets them: page by page, row by row, left to right."""
    by_id = {p.id: p for p in shotlist.panels}
    out: list[Panel] = []
    if comic is not None:
        for page in comic.pages:
            for s in sorted(page.slots, key=lambda s: (s.row, s.col)):
                if s.panel in by_id and by_id[s.panel] not in out:
                    out.append(by_id[s.panel])
    out += [p for p in shotlist.panels if p not in out]
    return out


def _voice(el: TextElement, panel: Panel, props: set[str]) -> tuple[str, Voice, str | None,
                                                                     str | None]:
    """(who speaks, voice, via device, who holds/wears the device)."""
    holders = {pp.prop: pp.held_by for pp in panel.props}
    if el.via:
        return el.speaker or el.via, Voice.DEVICE, el.via, holders.get(el.via)
    if (el.speaker and el.speaker in props) or el.kind == TextKind.DEVICE:
        who = el.speaker or "device"
        return who, Voice.DEVICE, who if who in props else None, holders.get(who)
    return el.speaker or "narrator", Voice.CHARACTER, None, None


def _positions(panel: Panel, comp: Composition | None) -> dict[str, float]:
    pc = comp.for_panel(panel.id) if comp else None
    if pc and pc.figures:
        return {f.character: f.x for f in pc.figures}
    return {c.character: c.placement.x for c in panel.characters}


def derive_dialogue(shotlist: ShotList, story: Story | None, comic: Comic | None,
                    props: Props | None = None, composition: Composition | None = None
                    ) -> Dialogue:
    prop_ids = {p.id for p in props.props} if props else set()
    scene_of = {b.id: b.scene for b in story.beats} if story else {}
    utts: list[Utterance] = []
    convs: list[Conversation] = []
    meta: dict[str, dict[str, dict]] = {}  # conversation → participant → facts
    xs: dict[str, dict[str, list[float]]] = {}
    cur: Conversation | None = None
    seen_scenes: dict[str, int] = {}
    for panel in reading_order(shotlist, comic):
        lines = [(i, t) for i, t in sorted(enumerate(panel.text), key=lambda it: it[1].order)
                 if TextKind(t.kind) in LINE_KINDS]
        if not lines:
            continue
        scene = scene_of.get(panel.beat) or "scene"
        if cur is None or cur.scene != scene:
            seen_scenes[scene] = seen_scenes.get(scene, 0) + 1
            n = seen_scenes[scene]
            cur = Conversation(id=f"conv-{scene}" + (f"-{n}" if n > 1 else ""), scene=scene)
            convs.append(cur)
            meta[cur.id], xs[cur.id] = {}, {}
        cur.panels.append(panel.id)
        here = {c.character for c in panel.characters}
        pos = _positions(panel, composition)
        for who, x in pos.items():
            xs[cur.id].setdefault(who, []).append(x)
        for i, t in lines:
            who, voice, via, worn = _voice(t, panel, prop_ids)
            m = meta[cur.id].setdefault(who, {"voice": voice, "via": via, "worn_by": worn})
            if m["worn_by"] is None and worn:
                m["worn_by"] = worn
            if voice == Voice.DEVICE:
                source = Source.DEVICE
            else:
                source = Source.ON_PANEL if who in here else Source.OFF_PANEL
            utts.append(Utterance(
                id=f"u{len(utts) + 1:02d}", conversation=cur.id, panel=panel.id, text_index=i,
                speaker=who, text=t.text, delivery=str(t.kind), source=source,
                emphasis=list(t.emphasis)))

    for c in convs:
        c.participants = _sides(meta[c.id], xs[c.id])

    turns: list[Turn] = []
    for u in utts:
        if turns and turns[-1].speaker == u.speaker and turns[-1].conversation == u.conversation:
            turns[-1].utterances.append(u.id)
        else:
            turns.append(Turn(id=f"t{len(turns) + 1:02d}", conversation=u.conversation,
                              speaker=u.speaker, utterances=[u.id]))
        u.turn = turns[-1].id
    for c in convs:
        c.turns = [t.id for t in turns if t.conversation == c.id]

    by_panel: dict[str, list[Utterance]] = {}
    for u in utts:
        by_panel.setdefault(u.panel, []).append(u)
    for mine in by_panel.values():
        for k, a in enumerate(mine):
            nxt = next((b for b in mine[k + 1:] if b.speaker == a.speaker), None)
            a.links_to = nxt.id if nxt else None
    return Dialogue(conversations=convs, turns=turns, utterances=utts)


def _sides(parts: dict[str, dict], xs: dict[str, list[float]]) -> list[Participant]:
    """The 180° rule: an on-panel speaker keeps the side they stand on; a device voice takes
    the side opposite whoever holds the device; two characters never share a side."""
    out: dict[str, Participant] = {}
    chars = [w for w, m in parts.items() if m["voice"] == Voice.CHARACTER]
    mean = {w: sum(xs[w]) / len(xs[w]) for w in chars if xs.get(w)}
    for w in chars:
        side = ("left" if mean[w] <= 0.5 else "right") if w in mean else "right"
        out[w] = Participant(id=w, side=side)
    placed = sorted((w for w in chars if w in mean), key=lambda w: (mean[w], w))
    if len(placed) > 1 and len({out[w].side for w in placed}) == 1:
        for k, w in enumerate(placed):
            out[w].side = "left" if k == 0 else "right"
    for w, m in parts.items():
        if m["voice"] != Voice.DEVICE:
            continue
        holder = m["worn_by"]
        if holder in out:
            hside = out[holder].side
        elif holder and xs.get(holder):
            hside = "left" if sum(xs[holder]) / len(xs[holder]) <= 0.5 else "right"
        else:
            hside = "left"
        out[w] = Participant(id=w, voice=Voice.DEVICE, via=m["via"], worn_by=holder,
                             side="right" if hside == "left" else "left")
    return [out[w] for w in parts]
