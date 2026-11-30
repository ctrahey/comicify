"""Token and media accounting.

Two views, both tracked in VCS:
  - `.comicify/usage.jsonl`: an append-only ledger of every paid call (LLM calls
    including clarification, retries and cache hits; image and video calls), i.e.
    what the project has *spent*.
  - `usage` on each manifest entry: what it cost to produce that artifact, i.e.
    what *this version of the comic* cost to make.

LLM calls are priced from their tokens (genai-prices). Image and video calls are
priced per output from the imaging model table (`imaging/models.yaml`) and carry
that estimate in `est_cost_usd`; their model names start with `fal:`.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
from collections import defaultdict
from typing import Any

from pydantic import BaseModel

from .project import Project


class Usage(BaseModel):
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cache_read_tokens: int = 0
    duration_s: float = 0.0
    # Media calls only (None for LLM calls, so token-only records stay unchanged on disk).
    images: int | None = None
    videos: int | None = None
    est_cost_usd: float | None = None  # per-output price from the model table

    @classmethod
    def from_run(cls, u: Any, duration_s: float) -> Usage:
        return cls(
            requests=u.requests,
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            reasoning_tokens=getattr(u, "output_reasoning_tokens", 0) or 0,
            cache_read_tokens=getattr(u, "cache_read_tokens", 0) or 0,
            duration_s=round(duration_s, 2),
        )

    def __add__(self, other: Usage) -> Usage:
        return Usage(**{f: _add(getattr(self, f), getattr(other, f))
                        for f in Usage.model_fields})

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def _add(a, b):
    if a is None and b is None:
        return None
    total = (a or 0) + (b or 0)
    return round(total, 6) if isinstance(total, float) else total


MEDIA_PROVIDERS = ("fal",)


def is_media_model(model: str) -> bool:
    return model.split(":", 1)[0] in MEDIA_PROVIDERS


class LedgerEntry(BaseModel):
    at: str
    stage: str
    model: str
    cached: bool
    usage: Usage  # for cache hits: the original cost, not new spend
    request_id: str | None = None  # provider request id (media calls)

    @property
    def spent(self) -> Usage:
        return Usage() if self.cached else self.usage


_lock = threading.Lock()


def ledger_path(project: Project):
    return project.state_dir / "usage.jsonl"


def record(project: Project, stage: str, model: str, usage: Usage, cached: bool,
           request_id: str | None = None) -> None:
    entry = LedgerEntry(at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                        stage=stage, model=model, cached=cached, usage=usage,
                        request_id=request_id)
    with _lock:
        project.state_dir.mkdir(parents=True, exist_ok=True)
        with ledger_path(project).open("a", encoding="utf-8") as f:
            f.write(entry.model_dump_json(exclude_none=True) + "\n")
    if not cached:
        from . import budget  # the active run's spend (and cap)
        budget.spent(stage, model, usage)


def ledger(project: Project) -> list[LedgerEntry]:
    path = ledger_path(project)
    if not path.exists():
        return []
    return [LedgerEntry.model_validate(json.loads(line))
            for line in path.read_text("utf-8").splitlines() if line.strip()]


def cost_usd(model: str, usage: Usage) -> float | None:
    """Price a call; None if the model is unknown.

    Media calls (image/video) use the estimate recorded with them; LLM calls are
    priced from genai-prices' published rates.
    """
    if not model or model in ("code", "test") or ":" not in model:
        return None
    if is_media_model(model):
        return usage.est_cost_usd
    provider, name = model.split(":", 1)
    try:
        from genai_prices import Usage as PriceUsage
        from genai_prices import calc_price
        price = calc_price(PriceUsage(input_tokens=usage.input_tokens,
                                      output_tokens=usage.output_tokens,
                                      cache_read_tokens=usage.cache_read_tokens or None),
                           model_ref=name, provider_id=provider)
        return float(price.total_price)
    except Exception:  # noqa: BLE001 — unknown model/provider: no price, not an error
        return None


class Spend(BaseModel):
    """What the project has spent to date (cache hits excluded), from the ledger."""
    llm_calls: int = 0
    llm_cost: float = 0.0
    media_calls: int = 0
    images: int = 0
    videos: int = 0
    media_cost: float = 0.0
    unpriced_calls: int = 0  # calls whose model has no known price

    @property
    def total(self) -> float:
        return self.llm_cost + self.media_cost

    def line(self) -> str:
        media = _n(self.images, "image") + (f", {_n(self.videos, 'video')}" if self.videos else "")
        text = (f"Spent to date: {_usd(self.total)} — LLM {_usd(self.llm_cost)} "
                f"({_n(self.llm_calls, 'call')}), images {_usd(self.media_cost)} "
                f"({media} in {_n(self.media_calls, 'call')})")
        if self.unpriced_calls:
            text += f"; {_n(self.unpriced_calls, 'call')} unpriced"
        return text


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _usd(v: float) -> str:
    return f"${v:,.2f}" if v == 0 or v >= 0.01 else "<$0.01"


def spend(project: Project) -> Spend:
    s = Spend()
    for e in ledger(project):
        if e.cached:
            continue
        c = cost_usd(e.model, e.usage)
        if is_media_model(e.model):
            s.media_calls += 1
            s.images += e.usage.images or 0
            s.videos += e.usage.videos or 0
            s.media_cost += c or 0.0
        else:
            s.llm_calls += 1
            s.llm_cost += c or 0.0
        if c is None and e.model not in ("code", "test"):  # offline models are free
            s.unpriced_calls += 1
    return s


def by_stage(items: list[tuple[str, str, Usage]]) -> dict[str, tuple[set[str], Usage]]:
    """Group (stage, model, usage) triples → {stage: (models, total usage)}."""
    out: dict[str, tuple[set[str], Usage]] = defaultdict(lambda: (set(), Usage()))
    for stage, model, u in items:
        models, total = out[stage]
        models.add(model)
        out[stage] = (models, total + u)
    return dict(out)
