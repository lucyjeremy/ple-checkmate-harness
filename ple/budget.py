"""One task's time, tokens and cost. Every model call is recorded here."""

from __future__ import annotations

import collections
import json
import math
import time
from typing import Any

from ple.config import Settings, usd


class Budget:
    """Tracks usage against the task's deadline and token cap."""

    RESERVE_SEC = 150  # kept back so the final message always gets out

    def __init__(self, session: Any, cfg: Settings):
        self.session, self.cfg = session, cfg
        self.started = time.monotonic()
        left = session.time_left()
        self.total_sec = left if left is not None else 6 * 3600.0
        if cfg.sec_cap:
            self.total_sec = min(self.total_sec, float(cfg.sec_cap))
        self.by_phase: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)

    # -- tokens ---------------------------------------------------------
    @property
    def tokens(self) -> int:
        return sum(c["input"] + c["output"] for c in self.by_phase.values())

    def phase_tokens(self, phase: str) -> int:
        c = self.by_phase[phase]
        return c["input"] + c["output"]

    def tokens_left(self) -> int:
        return self.cfg.token_cap - self.tokens

    async def record(self, phase: str, usage: dict[str, int]) -> None:
        c = self.by_phase[phase]
        c["calls"] += 1
        for key in ("input", "output", "cached"):
            c[key] += usage.get(key, 0)
        c["usd"] += usd(self.cfg.model, usage.get("input", 0), usage.get("output", 0), usage.get("cached", 0))
        await self.session.usage(
            self.cfg.model,
            input_tokens=usage.get("input", 0),
            output_tokens=usage.get("output", 0),
            cache_read_tokens=usage.get("cached", 0),
        )

    # -- time -----------------------------------------------------------
    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def time_left(self) -> float:
        left = self.session.time_left()
        raw = self.total_sec - self.elapsed()
        if left is not None:
            raw = min(raw, left)
        return raw - min(self.RESERVE_SEC, 0.1 * self.total_sec)

    # -- cost -----------------------------------------------------------
    def cost(self, phase: str | None = None) -> float:
        rows = [self.by_phase[phase]] if phase else list(self.by_phase.values())
        return float(sum(c["usd"] for c in rows))

    def usd_left(self) -> float:
        return self.cfg.usd_cap - self.cost() if self.cfg.usd_cap else math.inf

    async def event(self, kind: str, **fields: Any) -> None:
        """Logs one machine-readable line; scripts/analyse_runs.py reads these."""
        row = {
            "ev": kind,
            "t": round(self.elapsed(), 1),
            "tokens": self.tokens,
            "usd": round(self.cost(), 4),
            **fields,
        }
        line = "PLE " + json.dumps(row, ensure_ascii=False, default=str)
        print(line[:400], flush=True)  # `docker logs` shows it while the task runs
        await self.session.log(line)
