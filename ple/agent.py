"""The tool loop: one agent, one conversation at a time, with fences and compaction."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import math
import time
from collections import Counter
from typing import Any, Awaitable, Callable

from ple import prompts
from ple.budget import Budget
from ple.config import Settings
from ple.llm import Call, ContextFull, Rejected, Turn, make_chat, text_part
from ple.tools import REGISTER, Toolbox

MAX_NUDGES = 3
WRAP_UP_TURNS = 12  # turns left to an agent once it has been told to wrap up
MAX_CONTEXT_IMAGES = 90  # requests stop accepting images at 100
MAX_IMAGE_CHARS = 20_000_000  # and stop at about 30 MB in all
MAX_FORCED = 3  # context-overflow restarts before giving up


@dataclasses.dataclass
class Outcome:
    """How a stretch of work ended."""

    args: dict[str, Any] | None  # the arguments of finish/report, if it was called
    text: str  # the last text the model wrote
    reason: str  # done | text | fence | refused


class Agent:
    """Runs one role (solver or reviewer) until it calls its closing tool."""

    def __init__(
        self,
        phase: str,
        system: str,
        first: str,
        tools: list[dict[str, Any]],
        closing: str,
        box: Toolbox,
        budget: Budget,
        cfg: Settings,
        effort: str,
        read_only: bool = False,
        accept: Callable[[dict[str, Any]], Awaitable[str]] | None = None,
        chat_factory: Any = make_chat,
    ):
        self.phase, self.system, self.first, self.tools = phase, system, first, tools
        self.closing, self.box, self.budget, self.cfg = closing, box, budget, cfg
        self.effort, self.read_only, self.accept = effort, read_only, accept
        self.new_chat = lambda: chat_factory(cfg, system, tools, effort, box.s.log)
        self.chat = self.new_chat()
        self.chat.add_user([text_part(first)])
        self.pending: Call | None = None  # an accepted closing call, still unanswered
        self.context = self.images = self.image_chars = 0
        self.last_text = self.message = ""
        self.wrap_up = (prompts.WRAP_UP_REVIEW if read_only else prompts.WRAP_UP).format(tool=closing)
        self.seen: Counter[str] = Counter()

    async def run(self, until: float, token_cap: int, message: str = "", usd_cap: float = math.inf) -> Outcome:
        """Works until the closing tool is accepted or a fence is reached.

        Args:
            until: `time.monotonic()` value at which this stretch must end.
            token_cap: Tokens this stretch may use.
            message: What to tell the agent first, when it carries on after an
                accepted closing call.
            usd_cap: Dollars this stretch may use.
        """
        self.message = message
        if self.pending:
            self.chat.add_results([(self.pending, [text_part("Received.")], False)], message)
            self.pending = None
        elif message:
            self.chat.add_user([text_part(message)])
        start_tokens = self.budget.phase_tokens(self.phase)
        start_usd = self.budget.cost(self.phase)
        started = time.monotonic()
        nudges = refusals = forced = 0
        wrap_left: int | None = None
        while True:
            used = self.budget.phase_tokens(self.phase) - start_tokens
            spent = self.budget.cost(self.phase) - start_usd
            now = time.monotonic()
            empty = self.budget.tokens_left() <= 0 or self.budget.usd_left() <= 0
            if now >= until or used >= token_cap or spent >= usd_cap or empty or wrap_left == 0:
                return Outcome(None, self.last_text, "fence")
            late = now - started > 0.85 * (until - started) or used > 0.85 * token_cap or spent > 0.85 * usd_cap
            if late and wrap_left is None:
                wrap_left = WRAP_UP_TURNS
                self.chat.add_user([text_part(self.wrap_up)])
            elif wrap_left is not None:
                wrap_left -= 1
            full = self.images > MAX_CONTEXT_IMAGES or self.image_chars > MAX_IMAGE_CHARS
            if full or self.context > self.cfg.compact_at:
                await self.compact(until, wrap_left is not None)
            try:
                turn = await self._step(until)
            except asyncio.TimeoutError:
                return Outcome(None, self.last_text, "fence")
            except (ContextFull, Rejected) as exc:
                # Something in this conversation is too much for the API. A new
                # one, built from notes, leaves it behind.
                await self.budget.event("restart", phase=self.phase, why=f"{type(exc).__name__}: {str(exc)[:300]}")
                forced += 1
                if forced > MAX_FORCED:
                    if isinstance(exc, Rejected):
                        raise
                    return Outcome(None, self.last_text, "fence")
                await self.compact(until, wrap_left is not None, ask=False)
                continue
            if turn.text:
                self.last_text = turn.text
            if turn.stop == "refusal":
                refusals += 1
                if refusals > 3:
                    return Outcome(None, self.last_text, "refused")
                self.chat.add_user([text_part(prompts.REFUSED)])
                continue
            if turn.stop == "length":
                self.chat.add_user([text_part(prompts.CUT)])
                continue
            if not turn.calls:
                nudges += 1
                if nudges > MAX_NUDGES:
                    return Outcome(None, self.last_text, "text")
                self.chat.add_user([text_part(prompts.NUDGE.format(tool=self.closing))])
                continue
            done = await self._act(turn.calls, until)
            if done is not None:
                return Outcome(done, self.last_text, "done")

    async def _step(self, until: float, use_tools: bool = True) -> Turn:
        turn = await asyncio.wait_for(self.chat.step(use_tools), max(5.0, until - time.monotonic()))
        self.context = turn.context
        await self.budget.record(self.phase, turn.usage)
        await self.budget.event(
            "turn", phase=self.phase, stop=turn.stop, context=turn.context,
            tools=[c.name for c in turn.calls], said=turn.text[:300],
        )
        return turn

    async def _act(self, calls: list[Call], until: float) -> dict[str, Any] | None:
        """Runs a turn's calls and answers all of them in one message."""
        results: list[tuple[Call, list[dict[str, Any]], bool]] = []
        closing: Call | None = None
        i = 0
        while i < len(calls):
            if calls[i].name == self.closing:
                closing = closing or calls[i]
                if calls[i] is not closing:
                    results.append((calls[i], [text_part(f"call {self.closing} once")], True))
                i += 1
                continue
            j = i + 1
            if calls[i].name in Toolbox.PARALLEL:
                while j < len(calls) and calls[j].name in Toolbox.PARALLEL and j - i < 6:
                    j += 1
            batch = calls[i:j]
            answers = await asyncio.gather(*(self._one(c, until) for c in batch))
            results += [(c, parts, bad) for c, (parts, bad) in zip(batch, answers)]
            i = j
        if closing is not None:
            problem = closing.error
            if not problem and self.accept:
                problem = await self.accept(closing.args)
            if not problem:
                if not results:
                    self.pending = closing
                    return closing.args
                results.append((closing, [text_part("Received.")], False))
                self.chat.add_results(results)
                return closing.args
            results.append((closing, [text_part(problem)], True))
        pictures = [len(p["source"]["data"]) for _, parts, _ in results for p in parts if p["type"] == "image"]
        self.images += len(pictures)
        self.image_chars += sum(pictures)
        minutes = max(0, int((until - time.monotonic()) / 60))
        self.chat.add_results(results, f"[about {minutes} min left for this stage]")
        return None

    async def _one(self, call: Call, until: float) -> tuple[list[dict[str, Any]], bool]:
        began = time.monotonic()
        parts, bad = await self.box.run(call, self.read_only, max(10, int(until - began)))
        key = call.name + json.dumps(call.args, sort_keys=True, default=str)
        self.seen[key] += 1
        if self.seen[key] >= 4:
            parts = [*parts, text_part("[you have made this exact call several times; its result will not change]")]
        await self.budget.event(
            "tool", phase=self.phase, name=call.name, bad=bad, sec=round(time.monotonic() - began, 1),
            args=json.dumps(call.args, ensure_ascii=False, default=str)[:400],
        )
        return parts, bad

    async def compact(self, until: float, wrapping_up: bool = False, ask: bool = True) -> None:
        """Starts a fresh conversation from the agent's own notes.

        A new conversation, not an edited one: signed reasoning stays valid only
        in the exact history that produced it.
        """
        notes = ""
        if ask:
            self.chat.add_user([text_part(prompts.SUMMARY)])
            try:
                notes = (await self._step(until, use_tools=False)).text
            except (ContextFull, Rejected, asyncio.TimeoutError):
                pass
        resume = prompts.RESUME.format(notes=notes or f"(no notes; your last words were: {self.last_text[-3000:]})")
        if not self.read_only:  # a reviewer never sees the author's register
            try:
                register = (await self.box.fetch(REGISTER)).decode("utf-8", "replace")[-40_000:]
            except Exception:  # the register is optional, whatever stopped the read
                register = "(not written)"
            resume += prompts.RESUME_REGISTER.format(register=REGISTER, file=register)
        if self.message:  # such as the findings to deal with
            resume += prompts.RESUME_MESSAGE.format(message=self.message)
        self.chat = self.new_chat()
        self.chat.add_user([text_part(self.first + resume)])
        if wrapping_up:
            self.chat.add_user([text_part(self.wrap_up)])
        self.context = self.images = self.image_chars = 0
        await self.budget.event("compact", phase=self.phase, notes=len(notes))
