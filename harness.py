"""PLE harness: orchestration of one task.

    survey -> solve -> gate -> review (2 lenses, fresh contexts) -> fix -> optimise (once) -> review -> ...

The solver never grades itself: files are opened by code (`ple.gate`) and then
checked by reviewers that see the assignment, the sources and the finished
files, but not the solver's reasoning; later ones also see its short answers to
earlier findings. Every accepted state is snapshotted in the task container, so
a round that is cut off half-way is rolled back, and so is an optimised design
that a review faults and the solver cannot repair, or that no review reports on.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

import taskbridge
from ple import gate, prompts, tools
from ple.agent import Agent, Outcome
from ple.budget import Budget
from ple.config import Settings
from ple.llm import make_chat
from ple.tools import REGISTER, WORK, Toolbox

SEVERITY = {"hard": 0, "major": 1, "minor": 2}
MIN_ROUND_SEC = 900  # a review and its fixes need at least this long (less on short tasks)
MIN_ROUND_TOKENS = 6_000_000
OPTIMISE_SHARE = 0.5  # of what is left; the rest is kept for the review of the optimised design
REVIEW_SHARE = 0.6  # of what is left then, for that review
NO_OBJECTIVE = re.compile(r"\W*($|(none|n/?a|not applicable|no objective)\b(?! of\b))", re.I)
# Trivial jobs are not reviewed: few turns, one small file.
TRIVIAL_CALLS = 6


def is_open(finding: dict[str, Any]) -> bool:
    """Whether the reviewer says that the project does not settle this. In doubt, a finding counts as shown."""
    return str(finding.get("basis")).strip().lower() == "open"


def _count(rows: Any) -> int:
    return len(rows) if isinstance(rows, list) else 0


def findings_text(findings: list[dict[str, Any]]) -> str:
    rows = sorted(findings, key=lambda f: (is_open(f), SEVERITY.get(f.get("severity", "minor"), 2)))
    return "\n\n".join(
        f"{n}. [{f.get('severity')}{', open' * is_open(f)}] {f.get('requirement')}\n   where: {f.get('location')}"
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
        self.good: str | None = None  # name of the snapshot that a failed round goes back to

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
        self.gate_tries = 0
        if out.args is not None:
            self.s.final_message = str(out.args["summary"]).strip() or self.s.final_message
            if self.files and await self.box.snapshot(name, self.files):
                self.good = name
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

    def _room(self, share: float = 1.0) -> bool:
        """Whether a review and its fixes fit into this share of what is left."""
        need = min(MIN_ROUND_SEC, 0.15 * self.budget.total_sec)
        paid = self.budget.usd_left() * share > 0.1 * self.cfg.usd_cap
        return paid and self.budget.time_left() * share > need and self.budget.tokens_left() * share > MIN_ROUND_TOKENS

    # -- review and repair ------------------------------------------------
    async def _rounds(self, solver: Agent) -> None:
        last = self.cfg.max_review_rounds
        history: list[str] = []
        undone = ""
        optimised = doubted = False
        before: tuple[str, str, list[str]] | None = None  # to go back to until a review clears the optimised design
        unseen = False  # whether that design still waits for a review
        for n in range(1, last + 1):
            if not self._room():
                break
            found, objective, checked = await self._review(n, "\n\n".join(history), unseen)
            unseen = unseen and not checked
            shown = {f.get("severity") for f in found if not is_open(f)}
            if checked and "hard" not in shown:
                before = None
            elif before and "hard" in shown:  # a fix that fails must not lead back to a design known to be bad
                self.good, self.s.final_message, self.files = before
            # What the project does not settle starts no round of its own after the
            # first, except that a possible hard violation is put to the author: once,
            # and once more when the design has been optimised.
            doubt = n > 1 and not doubted and any(f.get("severity") == "hard" for f in found if is_open(f))
            doubted = doubted or doubt
            # The objective waits for hard violations only. Never in the last round, nor
            # without room for one more: an optimised design is always reviewed again.
            wanted = self.cfg.optimise and not optimised and n < last and "hard" not in shown
            goal = objective if wanted and self._room(1 - OPTIMISE_SHARE) else ""
            if not (shown & {"hard", "major"} or doubt or goal or (found and n == 1)):
                if checked:
                    break
                continue  # a review that was cut off is not a clean one
            if found:
                text = findings_text(found)
                message, share = undone + prompts.FIX.format(findings=text), 0.6 if n < last else 0.95
                done = await self._work(solver, n, "fix", message, share)
                if done is None:
                    break
                undone = ""
                history.append(prompts.ROUND.format(n=n, findings=text, answers=done.get("answers") or "(none)"))
            if goal and self._room(1 - OPTIMISE_SHARE):
                optimised = True
                state = (self.good, self.s.final_message, self.files) if self.good else None
                if await self._work(solver, n, "optimise", prompts.OPTIMISE.format(objective=goal), OPTIMISE_SHARE):
                    history.append(prompts.REWORKED)
                    before, unseen, doubted = state, True, False
                elif found or not checked:
                    undone = prompts.UNDONE  # the fixes before it still need their review
                else:
                    break
        if before and unseen:
            self.good, self.s.final_message, self.files = before
            await self._settle(Outcome(None, "", "no review of the optimised design"), "")

    async def _work(self, solver: Agent, n: int, kind: str, message: str, share: float) -> dict[str, Any] | None:
        """Gives the solver a share of what is left; returns its `finish` call, or None if the step was undone."""
        if self.budget.time_left() < min(300, 0.05 * self.budget.total_sec):
            out = Outcome(None, "", "no time left")
        else:
            out = await solver.run(
                time.monotonic() + self.budget.time_left() * share,
                int(self.budget.tokens_left() * share),
                message,
                self.budget.usd_left() * share,
            )
        kept = await self._settle(out, f"{kind}{n}")
        answers = str((out.args or {}).get("answers") or "")[:6000]
        await self.budget.event("round", n=n, name=f"{kind}{n}", kept=kept, reason=out.reason, answers=answers)
        return out.args

    async def _review(self, n: int, history: str, unseen: bool) -> tuple[list[dict[str, Any]], str, bool]:
        """Runs the reviewers side by side: their findings, the objective, and whether compliance was reported on.

        `unseen`: the design was just optimised. This review is the only check on
        it, and a failed fix can be undone, so the review gets the larger share.
        """
        lenses = [("compliance", prompts.LENS_COMPLIANCE), ("judgement", prompts.LENS_JUDGEMENT)]
        lenses = lenses[: max(1, self.cfg.reviewers if n == 1 else 1)]
        before = await self.box.digest(self.files)
        minutes = min(75.0, self.budget.time_left() * (REVIEW_SHARE if unseen else 0.4) / 60)
        part = REVIEW_SHARE if unseen else 0.25  # of the tokens and dollars, for each reviewer
        got = await asyncio.gather(
            *(self._reviewer(n, name, lens, history, minutes, part) for name, lens in lenses), return_exceptions=True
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
            if not NO_OBJECTIVE.match(goal):
                objective = objective or goal
            await self.budget.event(
                "review", n=n, lens=name, findings=r.get("findings"), checked=_count(r.get("requirements_checked")),
                objective=goal[:600],
            )
        return found, objective, isinstance(got[0], dict)

    async def _reviewer(
        self, n: int, name: str, lens: str, history: str, minutes: float, part: float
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
                previous=prompts.REVIEW_PREVIOUS.format(history=tools.clip(history, 90_000)) if history else "",
            ),
            [*tools.READ_TOOLS, *(tools.MCP_TOOLS if self.box.apps else []), tools.REPORT],
            "report", self.box, self.budget, self.cfg, self.cfg.review_effort,
            read_only=True, accept=self._report_ok, chat_factory=self.chats,
        )
        cap = min(self.cfg.review_token_cap, int(self.budget.tokens_left() * part))
        out = await reviewer.run(time.monotonic() + minutes * 60, cap, usd_cap=self.budget.usd_left() * part)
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
    except taskbridge.Cancelled:
        raise
    except Exception as exc:  # the model is gone for good, or the harness failed: files that were accepted still count
        await task.budget.event("model_failure", error=f"{type(exc).__name__}: {exc}"[:800], good=task.good)
        if task.good:
            await task.box.restore(task.good)
        if not session.final_message:
            raise
        return session.final_message
