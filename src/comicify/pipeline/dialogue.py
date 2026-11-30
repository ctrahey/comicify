"""The dialogue stage (code): `structured/dialogue.yaml` from the shot list."""

from __future__ import annotations

from ..lettering.dialogue import derive_dialogue
from ..models import Comic, Composition, Dialogue, Props, ShotList, Story
from .core import Context, Job, Output

VERSION = 1


class DialogueStage:
    name = "dialogue"

    def jobs(self, ctx: Context) -> list[Job]:
        st = ctx.store
        inputs = [st.path(ShotList), st.path(Story), st.path(Comic), st.path(Props)]
        if st.path(Composition).exists():
            inputs.append(st.path(Composition))

        def produce() -> Output:
            from .blocking import composition
            return Output(derive_dialogue(st.shotlist(), st.story(), st.comic(), st.props(),
                                          composition(ctx)))

        return [Job(stage=self.name, key="dialogue", output=st.path(Dialogue),
                    produced_by=f"dialogue@code-v{VERSION}", inputs=inputs, produce=produce)]
