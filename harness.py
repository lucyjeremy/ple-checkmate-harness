"""PLE harness: orchestration of one task.

    survey -> solve -> gate -> review (2 lenses, fresh contexts) -> fix -> ... -> optimise

The solver never grades itself: files are opened by code (`ple.gate`) and then
checked by reviewers that see the assignment, the sources and the finished
files, but not the solver's reasoning. Every accepted state is snapshotted in
the task container, so a round that is cut off half-way is rolled back.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import taskbridge
from ple import gate, prompts, tools
from ple.agent import Agent
from ple.budget import Budget
from ple.config import Settings
from ple.llm import ModelFailure, make_chat
from ple.tools import REGISTER, WORK, Toolbox

SEVERITY = {"hard": 0, "major": 1, "minor": 2}
MIN_ROUND_SEC = 900  # a review and its fixes need at least this long (less on short tasks)
MIN_ROUND_TOKENS = 6_000_000
# Trivial jobs are not reviewed: few turns, one small file.
TRIVIAL_CALLS = 6


def findings_text(findings: list[dict[str, Any]]) -> str:
    rows = sorted(findings, key=lambda f: SEVERITY.get(f.get("severity", "minor"), 2))
    return "\n\n".join(
        f"{n}. [{f.get('severity')}] {f.get('requirement')}\n   where: {f.get('location')}"
        f"\n   evidence: {f.get('evidence')}\n   suggested fix: {f.get('fix')}"
        for n, f in enumerate(rows, 1)
    )


class Task:
    """Everything one task needs while it runs."""

    def __init__(self, session: taskbridge.Session, cfg: Settings, chat_factory: Any = make_chat):
        self.s, self.cfg, self.chats = session, cfg, chat_factory
        self.budget = Budget(session, cfg)
        self.box = Toolbox(session, cfg)
        self.survey = self.apps = ""
        self.files: list[str] = []
        self.gate_tries = 0
        self.good: str | None = None  # name of the last accepted snapshot

    async def solve(self) -> str:
        self.survey = await self.box.survey()
        if self.s.mcp_servers:
            self.apps = prompts.APPS.format(catalogue=await self.box.connect_apps())
        mine = [*tools.READ_TOOLS, *tools.WRITE_TOOLS, *(tools.MCP_TOOLS if self.box.apps else []), tools.FINISH]
        total = self.budget.time_left()
        solver = Agent(
            "solve",
            prompts.SOLVER.format(register=REGISTER, work=WORK),
            prompts.FIRST.format(
                instruction=self.s.instruction, workdir=self.s.workdir, survey=self.survey, apps=self.apps,
                minutes=int(total * self.cfg.solve_time_share / 60),
            ),
            mine, "finish", self.box, self.budget, self.cfg, self.cfg.effort,
            accept=self._gate, chat_factory=self.chats,
        )
        out = await solver.run(
            time.monotonic() + total * self.cfg.solve_time_share,
            int(self.cfg.token_cap * self.cfg.solve_token_share),
            usd_cap=self.budget.usd_left() * self.cfg.solve_token_share,
        )
        await self._settle(out, "draft")
        await self.budget.event("draft", reason=out.reason, files=self.files, good=self.good)
        if self._trivial():
            return self.s.final_message
        await self._rounds(solver)
        await self.budget.event(
            "end", good=self.good, usd_by_phase={p: round(self.budget.cost(p), 4) for p in self.budget.by_phase}
        )
        return self.s.final_message

    # -- acceptance -------------------------------------------------------
    async def _gate(self, args: dict[str, Any]) -> str:
        """Checks a `finish` call; returns what to tell the solver, or ""."""
        paths = args.get("deliverables")
        if not isinstance(paths, list) or not isinstance(args.get("summary"), str):
            return "finish needs a summary (text) and deliverables (a list of paths)"
        rep = await gate.check(self.s, self.box, [self.box.abspath(p) for p in paths if p], self.s.instruction)
        self.gate_tries += 1
        await self.budget.event("gate", tries=self.gate_tries, blockers=rep.blockers, warnings=rep.warnings)
        if rep.blockers and self.gate_tries <= 5:
            return prompts.GATE.format(report=rep.text())
        if rep.warnings and self.gate_tries == 1:
            return prompts.GATE_WARN.format(report=rep.text())
        self.files = rep.files
        return ""

    async def _settle(self, out: Any, name: str) -> bool:
        """Keeps an accepted state, or returns to the last one that was."""
        if out.args is not None:
            self.s.final_message = str(out.args["summary"]).strip() or self.s.final_message
            if self.files and await self.box.snapshot(name, self.files):
                self.good = name
            self.gate_tries = 0
            return True
        if self.good:
            await self.box.restore(self.good)
            await self.budget.event("rollback", to=self.good, reason=out.reason)
            return False
        # No accepted draft yet: keep whatever was written, so that it can still be
        # reviewed and finished.
        self.s.final_message = out.text or self.s.final_message
        self.files = [f for f, _, new in (await self.box.list_path(self.s.workdir))[1] if new]
        if self.files and await self.box.snapshot(name, self.files):
            self.good = name
        return False

    def _trivial(self) -> bool:
        calls = self.budget.by_phase["solve"]["calls"]
        return calls <= TRIVIAL_CALLS and len(self.files) <= 1

    def _room(self) -> bool:
        need = min(MIN_ROUND_SEC, 0.15 * self.budget.total_sec)
        paid = self.budget.usd_left() > 0.1 * self.cfg.usd_cap
        return paid and self.budget.time_left() > need and self.budget.tokens_left() > MIN_ROUND_TOKENS

    # -- review and repair ------------------------------------------------
    async def _rounds(self, solver: Agent) -> None:
        previous: list[dict[str, Any]] = []
        optimised = False
        for n in range(1, self.cfg.max_review_rounds + 1):
            if not self._room():
                break
            found, objective = await self._review(n, previous)
            serious = [f for f in found if f.get("severity") in ("hard", "major")]
            if serious or (found and n == 1):
                message, name, previous = prompts.FIX.format(findings=findings_text(found)), f"fix{n}", found
            elif self.cfg.optimise and objective and not optimised and n < self.cfg.max_review_rounds:
                # Never in the last round: an optimised design is always reviewed again.
                message, name, previous = prompts.OPTIMISE.format(objective=objective), f"optimise{n}", []
                optimised = True
            else:
                break
            if self.budget.time_left() < min(300, 0.05 * self.budget.total_sec):
                break
            share = 0.6 if n < self.cfg.max_review_rounds else 0.95
            out = await solver.run(
                time.monotonic() + self.budget.time_left() * share,
                int(self.budget.tokens_left() * share),
                message,
                self.budget.usd_left() * share,
            )
            kept = await self._settle(out, name)
            await self.budget.event("round", n=n, name=name, kept=kept, reason=out.reason)
            if not kept:
                break

    async def _review(self, n: int, previous: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
        """Runs the reviewers side by side and merges their findings."""
        lenses = [("compliance", prompts.LENS_COMPLIANCE), ("judgement", prompts.LENS_JUDGEMENT)]
        lenses = lenses[: max(1, self.cfg.reviewers if n == 1 else 1)]
        before = await self.box.digest(self.files)
        minutes = min(75.0, self.budget.time_left() * 0.4 / 60)
        got = await asyncio.gather(
            *(self._reviewer(n, name, lens, previous, minutes) for name, lens in lenses), return_exceptions=True
        )
        if await self.box.digest(self.files) != before and self.good:
            await self.box.restore(self.good)  # a reviewer touched the files
            await self.budget.event("rollback", to=self.good, reason="review changed files")
        found: list[dict[str, Any]] = []
        objective = ""
        for (name, _), r in zip(lenses, got):
            if isinstance(r, (taskbridge.Cancelled, asyncio.CancelledError)):
                raise r
            if isinstance(r, BaseException) or r is None:
                await self.budget.event("review_failed", lens=name, error=repr(r)[:500])
                continue
            found += [f for f in r.get("findings") or [] if isinstance(f, dict)]
            goal = str(r.get("objective") or "").strip()
            if goal.lower().rstrip(".") not in ("", "none", "n/a"):
                objective = objective or goal
            await self.budget.event(
                "review", n=n, lens=name, findings=r.get("findings"), checked=len(r.get("requirements_checked") or []),
                objective=goal[:600],
            )
        return found, objective

    async def _reviewer(
        self, n: int, name: str, lens: str, previous: list[dict[str, Any]], minutes: float
    ) -> dict[str, Any] | None:
        scratch = f"{WORK}/review_{n}_{name}"
        await self.box.sh(f"mkdir -p {scratch}")
        phase = f"review{n}-{name}"
        reviewer = Agent(
            phase,
            prompts.REVIEWER.format(lens=lens, scratch=scratch, minutes=int(minutes)),
            prompts.REVIEW_FIRST.format(
                instruction=self.s.instruction, files="\n".join(self.files) or "(no file was declared)",
                summary=self.s.final_message, workdir=self.s.workdir, survey=self.survey, apps=self.apps,
                previous=prompts.REVIEW_PREVIOUS.format(findings=findings_text(previous)) if previous else "",
            ),
            [*tools.READ_TOOLS, *(tools.MCP_TOOLS if self.box.apps else []), tools.REPORT],
            "report", self.box, self.budget, self.cfg, self.cfg.review_effort,
            read_only=True, accept=self._report_ok, chat_factory=self.chats,
        )
        cap = min(self.cfg.review_token_cap, self.budget.tokens_left() // 4)
        out = await reviewer.run(time.monotonic() + minutes * 60, cap, usd_cap=self.budget.usd_left() / 4)
        return out.args

    @staticmethod
    async def _report_ok(args: dict[str, Any]) -> str:
        found = args.get("findings")
        if not isinstance(found, list) or not all(isinstance(f, dict) and f.get("severity") in SEVERITY for f in found):
            return "findings must be a list of objects whose severity is hard, major or minor"
        return ""


async def solve(session: taskbridge.Session) -> str:
    """Entry point for `serve.py`: runs one task and returns its final message."""
    cfg = Settings.from_env()
    task = Task(session, cfg)
    await session.log(f"PLE {json.dumps({'ev': 'start', 'model': cfg.model, 'effort': cfg.effort})}")
    try:
        return await task.solve()
    except ModelFailure as exc:
        # The model is gone for good. Files that were accepted still count.
        await task.budget.event("model_failure", error=str(exc)[:800], good=task.good)
        if task.good:
            await task.box.restore(task.good)
        if not session.final_message:
            raise
        return session.final_message
