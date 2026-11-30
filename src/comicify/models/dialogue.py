"""Dialogue: conversations across panels, turns, utterances (derived in code from the shot list).

The shot list says *what* is said in each panel (text, speaker, delivery, and `via`
for a voice carried by a device). This intermediate adds the structure a letterer
needs (`creativity-spike/research/05-dialogue.md`, E15):

- **conversations** span the panels of one scene; each participant keeps one
  **side** for the whole conversation (the 180° rule for dialogue); a device voice
  takes the side opposite the character holding or wearing the device;
- **turns** are runs of one speaker, and may cross panels;
- **links** join one speaker's lines within a panel, in order, even with another
  speaker's line between them (the A–B–A stack);
- **source** belongs to the line, not the person: `on-panel` when the shot list
  lists the speaker in the panel (even if the blocking crops them out), `off-panel`
  when they are not in the panel at all, `device` for a voice through a device.

It is derived deterministically (`comicify.lettering.dialogue`); edit the shot list,
not this file.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field

from .base import Artifact, Model, Slug

Side = Literal["left", "right"]


class Voice(StrEnum):
    CHARACTER = "character"
    DEVICE = "device"  # heard through a device (an earpiece, a watch, a phone)


class Source(StrEnum):
    ON_PANEL = "on-panel"
    OFF_PANEL = "off-panel"
    DEVICE = "device"


class Participant(Model):
    id: str = Field(description="Character id, or a prop id for a device that speaks itself.")
    voice: Voice = Voice.CHARACTER
    via: str | None = Field(default=None, description="The device (prop id) carrying the voice.")
    worn_by: str | None = Field(default=None,
                                description="Who holds or wears that device, if anyone.")
    side: Side = "left"


class Conversation(Model):
    id: str
    scene: str | None = None
    panels: list[Slug] = Field(default_factory=list)
    participants: list[Participant] = Field(default_factory=list)
    turns: list[str] = Field(default_factory=list)

    def participant(self, who: str) -> Participant | None:
        return next((p for p in self.participants if p.id == who), None)


class Turn(Model):
    id: str
    conversation: str
    speaker: str
    utterances: list[str]


class Utterance(Model):
    id: str
    conversation: str
    panel: Slug
    text_index: int = Field(description="Index into the shot-list panel's `text` list.")
    speaker: str
    text: str
    delivery: str = Field(description="speech | thought | whisper | shout | device")
    source: Source = Source.ON_PANEL
    turn: str = ""
    links_to: str | None = Field(default=None,
                                 description="The same speaker's next utterance in this panel.")
    emphasis: list[str] = Field(default_factory=list)


class Dialogue(Artifact):
    KIND = "dialogue"

    conversations: list[Conversation] = Field(default_factory=list)
    turns: list[Turn] = Field(default_factory=list)
    utterances: list[Utterance] = Field(default_factory=list)

    def for_panel(self, panel_id: str) -> list[Utterance]:
        return [u for u in self.utterances if u.panel == panel_id]

    def conversation_of(self, panel_id: str) -> Conversation | None:
        return next((c for c in self.conversations if panel_id in c.panels), None)
