"""Per-run spend: a cap on new paid calls, and a log of what each run spent.

Configured in the project's `comicify.toml` (run settings, not creative choices):

    [render]
    spend_cap_usd = 2.0   # stop starting new paid calls once a run would pass this
    workers = 4           # panels rendered concurrently

Every paid call (image, vision, LLM) asks the active run for room *before* it starts
(`reserve`, with an estimate) and reports its real cost after (through the usage
ledger's `record`). Cache hits are free and never refused, so a capped run still
replays everything already paid for. Once one call is refused, the run is *stopped*:
no further paid call starts, the jobs that needed one fail with `SpendCapReached`, and
the command reports what was left undrawn. A re-run (with a higher cap, or next time)
picks up exactly there, replaying the finished work from the caches.

`.comicify/runs.jsonl` gets one line per run: the command, the cap, and spend split
into images, vision and LLM.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from .project import Project
from .usage import Usage, cost_usd, is_media_model

CONFIG_FILENAME = "comicify.toml"
DEFAULT_WORKERS = 4
# Reservation estimates for calls priced only afterwards (tokens): generous, so the cap
# holds with several calls in flight. The real cost replaces the estimate on return.
VISION_ESTIMATE = 0.02
LLM_ESTIMATE = 0.10


class SpendCapReached(RuntimeError):
    """A paid call would pass the run's spend cap; nothing was sent."""


@dataclass(frozen=True)
class RunConfig:
    spend_cap_usd: float | None = None
    workers: int = DEFAULT_WORKERS

    @classmethod
    def load(cls, project: Project) -> RunConfig:
        path = project.root / CONFIG_FILENAME
        data = tomllib.loads(path.read_text("utf-8")).get("render", {}) if path.exists() else {}
        cap = data.get("spend_cap_usd")
        return cls(spend_cap_usd=float(cap) if cap not in (None, "", "none") else None,
                   workers=max(1, int(data.get("workers", DEFAULT_WORKERS))))


def category(stage: str, model: str) -> str:
    if is_media_model(model):
        return "images"
    return "vision" if stage.startswith("vision") else "llm"


@dataclass
class RunSpend:
    """What one command run has spent, and the cap on what it may still start."""

    cap: float | None = None
    spent: dict[str, float] = field(default_factory=lambda: {"images": 0.0, "vision": 0.0,
                                                             "llm": 0.0})
    calls: dict[str, int] = field(default_factory=lambda: {"images": 0, "vision": 0, "llm": 0})
    images: int = 0
    reserved: float = 0.0
    stopped: bool = False
    refused: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def total(self) -> float:
        return sum(self.spent.values())

    def reserve(self, estimate: float, what: str = "") -> None:
        """Make room for one paid call, or raise `SpendCapReached` (and stop the run)."""
        with self._lock:
            if self.cap is not None and (
                    self.stopped or self.total + self.reserved + estimate > self.cap + 1e-9):
                self.stopped = True
                self.refused += 1
                raise SpendCapReached(
                    f"spend cap ${self.cap:.2f} reached (${self.total:.2f} spent this run)"
                    + (f"; not starting {what}" if what else ""))
            self.reserved += estimate

    def release(self, estimate: float) -> None:
        with self._lock:
            self.reserved = max(0.0, self.reserved - estimate)

    def add(self, stage: str, model: str, usage: Usage) -> None:
        cat = category(stage, model)
        cost = cost_usd(model, usage) or 0.0
        with self._lock:
            self.spent[cat] += cost
            self.calls[cat] += 1
            self.images += usage.images or 0

    def line(self) -> str:
        def usd(v):
            return f"${v:,.2f}" if v == 0 or v >= 0.01 else "<$0.01"
        text = (f"This run: {usd(self.total)} — images {usd(self.spent['images'])} "
                f"({self.calls['images']} calls), vision {usd(self.spent['vision'])} "
                f"({self.calls['vision']} calls), LLM {usd(self.spent['llm'])} "
                f"({self.calls['llm']} calls)")
        if self.cap is not None:
            text += f"; cap {usd(self.cap)}" + (" (reached)" if self.stopped else "")
        return text


_active: RunSpend | None = None
_active_lock = threading.Lock()


def active() -> RunSpend | None:
    return _active


@contextmanager
def run_spend(cap: float | None = None) -> Iterator[RunSpend]:
    """Track (and cap) every paid call made inside the block, from any thread."""
    global _active
    run = RunSpend(cap=cap)
    with _active_lock:
        previous, _active = _active, run
    try:
        yield run
    finally:
        with _active_lock:
            _active = previous


def reserve(estimate: float, what: str = "") -> None:
    if (run := _active) is not None:
        run.reserve(estimate, what)


def release(estimate: float) -> None:
    if (run := _active) is not None:
        run.release(estimate)


def spent(stage: str, model: str, usage: Usage) -> None:
    """Called by the usage ledger for every non-cached call."""
    if (run := _active) is not None:
        run.add(stage, model, usage)


def log_run(project: Project, command: str, run: RunSpend, left: list[str] = ()) -> None:
    """Append this run's spend to `.comicify/runs.jsonl`."""
    entry = {"at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "command": command,
             "cap_usd": run.cap, "total_usd": round(run.total, 4),
             "spent_usd": {k: round(v, 4) for k, v in run.spent.items()},
             "calls": dict(run.calls), "images": run.images, "cap_reached": run.stopped,
             "left": list(left)}
    project.state_dir.mkdir(parents=True, exist_ok=True)
    with (project.state_dir / "runs.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
