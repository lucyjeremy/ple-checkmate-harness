"""Append-only conversations with a model, one class per API family.

Claude goes through the Anthropic Messages API (streamed); every other model
goes through OpenAI Chat Completions. Both keep the provider's own assistant
turns verbatim, because both families reject or lose a turn's reasoning when it
comes back changed (Claude's signed thinking blocks, Gemini's thought
signatures). History is therefore never edited: a conversation that has grown
too long is replaced by a new one (see `Agent.compact`).
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
import os
import re
from typing import Any

from ple.config import Settings

CONTEXT_FULL = re.compile(
    r"prompt is too long|context.?(length|window|limit)|maximum context|too many tokens"
    r"|input token count|exceed[^.]{0,40}(token|context)|request_too_large",
    re.I,
)
RETRY_WAITS = (5, 15, 30, 60, 120, 240, 300)
# Error events that are final; any other one (overloaded, api_error, rate limit, timeout) is retried.
STREAM_ERRORS = {
    "invalid_request_error": 400, "authentication_error": 401, "billing_error": 402, "permission_error": 403,
    "not_found_error": 404, "request_too_large": 413,
}


class ContextFull(Exception):
    """The conversation no longer fits the model's window."""


class ModelFailure(Exception):
    """The model call failed for good."""


class Rejected(ModelFailure):
    """The API refuses this conversation (HTTP 400); a new one may be accepted."""


@dataclasses.dataclass
class Call:
    id: str
    name: str
    args: dict[str, Any]
    error: str = ""  # why the arguments could not be used


@dataclasses.dataclass
class Turn:
    text: str
    calls: list[Call]
    stop: str  # end | tools | length | refusal
    usage: dict[str, int]

    @property
    def context(self) -> int:
        """Tokens the next request will carry at least."""
        return self.usage.get("input", 0) + self.usage.get("output", 0)


def text_part(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def image_part(data_b64: str, media_type: str) -> dict[str, Any]:
    return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data_b64}}


def _retryable(status: int | None) -> bool:
    return status is None or status in (408, 409, 429) or status >= 500


async def _with_retries(call: Any, log: Any, classify: Any) -> Any:
    """Runs `call()`, retrying rate limits, outages and dropped streams.

    The SDKs retry a request that failed before its response started. This loop
    adds what they cannot: a stream that broke half-way (the partial reply is
    discarded) and outages longer than their few seconds of backoff. It waits an
    outage out for as long as the caller's own time limit allows.
    """
    waits = itertools.chain(RETRY_WAITS, itertools.repeat(RETRY_WAITS[-1]))
    odd = 0  # failures that are neither an HTTP answer nor a connection problem
    while True:
        try:
            return await call()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # classified just below, and re-raised if fatal
            kind, status = classify(exc)
            if kind == "fatal":
                raise
            message = str(exc)
            if status in (400, 413) and CONTEXT_FULL.search(message):
                raise ContextFull(message[:300]) from exc
            if status == 400:
                raise Rejected(message[:600]) from exc
            odd += isinstance(exc, ValueError)
            if odd > 6 or not _retryable(status):
                raise ModelFailure(f"{type(exc).__name__}: {message[:600]}") from exc
            wait = next(waits)
            await log(f"model call failed ({type(exc).__name__}: {message[:200]}); retry in {wait}s")
            await asyncio.sleep(wait)


class ClaudeChat:
    """A conversation on the Anthropic Messages API."""

    # Request options this gateway refused, given up one at a time. Shared by all
    # conversations, so that each refusal is paid for once.
    refused: set[str] = set()
    OPTIONS = (("ttl", r"ttl|cache_control"), ("effort", r"output_config|effort"), ("thinking", r"adaptive|thinking\.type"))

    def __init__(self, cfg: Settings, system: str, tools: list[dict[str, Any]], effort: str, log: Any):
        import anthropic

        self._sdk = anthropic
        self.cfg, self.effort, self.log = cfg, effort, log
        self.client = anthropic.AsyncAnthropic(
            api_key=os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("MODEL_API_KEY") or "none",
            max_retries=3,
            # Opus 5.6 can reason for minutes between bytes; the egress proxy
            # itself gives up after 30 minutes of silence.
            timeout=anthropic.Timeout(1800.0, connect=30.0),
        )
        self.system = system
        self.tools = tools
        self.messages: list[dict[str, Any]] = []

    def _mark(self) -> dict[str, str]:
        mark = {"type": "ephemeral"}
        if self.cfg.cache_ttl == "1h" and "ttl" not in self.refused:
            mark["ttl"] = "1h"
        return mark

    def add_user(self, parts: list[dict[str, Any]]) -> None:
        self.messages.append({"role": "user", "content": list(parts)})

    def add_results(self, results: list[tuple[Call, list[dict[str, Any]], bool]], note: str = "") -> None:
        blocks: list[dict[str, Any]] = [
            {"type": "tool_result", "tool_use_id": c.id, "content": parts, **({"is_error": True} if bad else {})}
            for c, parts, bad in results
        ]
        if note:
            blocks.append(text_part(note))
        self.messages.append({"role": "user", "content": blocks})

    def _marked(self) -> list[dict[str, Any]]:
        """Copies the message list with cache marks on the last two user turns.

        Marks are not part of the content, so moving them is not an edit. Two of
        them keep the cache readable when one turn returns many tool results.
        """
        out = list(self.messages)
        users = [i for i, m in enumerate(out) if m["role"] == "user"][-2:]
        for i in users:
            blocks = list(out[i]["content"])
            blocks[-1] = {**blocks[-1], "cache_control": self._mark()}
            out[i] = {**out[i], "content": blocks}
        return out

    def _classify(self, exc: Exception) -> tuple[str, int | None]:
        if isinstance(exc, self._sdk.APIStatusError) and exc.status_code >= 400:
            return "api", exc.status_code
        if isinstance(exc, self._sdk.APIStatusError):  # an error event in a stream that had begun with HTTP 200
            return "api", STREAM_ERRORS.get(str(exc.type))
        if isinstance(exc, (self._sdk.APIError, ValueError, OSError)):
            return "api", None  # connection, mid-stream error event, unparsable stream
        if type(exc).__module__.split(".")[0] in ("httpx", "httpx2", "httpcore", "httpcore2", "h11"):
            return "api", None
        return "fatal", None

    async def step(self, use_tools: bool = True) -> Turn:
        async def call() -> Any:
            options: dict[str, Any] = {}
            if "effort" not in self.refused:
                options["output_config"] = {"effort": self.effort}
            if "thinking" not in self.refused:
                options["thinking"] = {"type": "adaptive"}
            async with self.client.messages.stream(
                model=self.cfg.model,
                max_tokens=self.cfg.max_output,
                system=[{"type": "text", "text": self.system, "cache_control": self._mark()}],
                tools=self.tools,
                tool_choice={"type": "auto" if use_tools else "none"},
                messages=self._marked(),
                **options,
            ) as stream:
                try:
                    message = await stream.get_final_message()
                except (AssertionError, RuntimeError) as exc:  # the SDK's answer to a stream without its first event
                    raise ValueError(f"the stream is empty or broken: {exc!r}") from exc
            if message.stop_reason is None:
                raise ValueError("the stream ended without a stop reason")
            return message

        while True:
            try:
                reply = await _with_retries(call, self.log, self._classify)
                break
            except Rejected as exc:
                blamed = [n for n, p in self.OPTIONS if n not in self.refused and re.search(p, str(exc), re.I)]
                if not blamed:
                    raise
                self.refused.add(blamed[0])
                await self.log(f"the gateway refused {blamed[0]}; going on without it: {str(exc)[:200]}")
        u = reply.usage
        hit, wrote = u.cache_read_input_tokens or 0, u.cache_creation_input_tokens or 0
        usage = {"input": u.input_tokens + hit + wrote, "output": u.output_tokens, "cached": hit}
        text = "\n".join(b.text for b in reply.content if b.type == "text").strip()
        uses = [b for b in reply.content if b.type == "tool_use"]
        if reply.stop_reason == "refusal":
            return Turn(text, [], "refusal", usage)  # the turn is not kept
        if reply.stop_reason == "tool_use" and uses:
            self.messages.append({"role": "assistant", "content": reply.content})
            calls = [
                Call(b.id, b.name, b.input if isinstance(b.input, dict) else {},
                     "" if isinstance(b.input, dict) else "the arguments are not a JSON object")
                for b in uses
            ]
            return Turn(text, calls, "tools", usage)
        cut = reply.stop_reason in ("max_tokens", "model_context_window_exceeded")
        if not uses and any(b.type == "text" and b.text.strip() for b in reply.content):
            self.messages.append({"role": "assistant", "content": reply.content})
        # A reply cut inside a tool call (or with no text at all) is dropped whole.
        return Turn(text, [], "length" if cut else "end", usage)


class OpenAIChat:
    """A conversation on OpenAI Chat Completions (Gemini, GLM, gpt-oss, ...)."""

    def __init__(self, cfg: Settings, system: str, tools: list[dict[str, Any]], effort: str, log: Any):
        import openai

        self._sdk = openai
        self.cfg, self.effort, self.log = cfg, effort, log
        self.client = openai.AsyncOpenAI(
            base_url=os.environ.get("MODEL_BASE_URL"),
            api_key=os.environ.get("MODEL_API_KEY") or "none",
            max_retries=3,
            timeout=1800,
        )
        self.tools = [
            {
                "type": "function",
                "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]},
            }
            for t in tools
        ]
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
        self.no_effort = False

    def _content(self, parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for p in parts:
            if p["type"] == "text":
                out.append(p)
            elif self.cfg.vision:
                s = p["source"]
                out.append({"type": "image_url", "image_url": {"url": f"data:{s['media_type']};base64,{s['data']}"}})
        return out

    def add_user(self, parts: list[dict[str, Any]]) -> None:
        self.messages.append({"role": "user", "content": self._content(parts)})

    def add_results(self, results: list[tuple[Call, list[dict[str, Any]], bool]], note: str = "") -> None:
        images: list[dict[str, Any]] = []
        for c, parts, bad in results:
            text = "\n".join(p["text"] for p in parts if p["type"] == "text")
            if bad:
                text = f"error: {text}"
            pics = [p for p in parts if p["type"] == "image"]
            if pics:  # a tool message carries text only, so its images follow it
                images += [text_part(f"Image returned by {c.name} (call {c.id}):"), *pics]
            self.messages.append({"role": "tool", "tool_call_id": c.id, "content": text or "(no output)"})
        extra = images + ([text_part(note)] if note else [])
        if extra:
            self.messages.append({"role": "user", "content": self._content(extra)})

    def _classify(self, exc: Exception) -> tuple[str, int | None]:
        if isinstance(exc, self._sdk.APIStatusError):
            return "api", exc.status_code
        if isinstance(exc, (self._sdk.APIError, ValueError, OSError)):
            return "api", None
        return "fatal", None

    async def step(self, use_tools: bool = True) -> Turn:
        async def call() -> Any:
            extra = {} if self.no_effort else {"reasoning_effort": self.effort}
            try:
                reply = await self.client.chat.completions.create(
                    model=self.cfg.model,
                    messages=self.messages,
                    tools=self.tools,
                    tool_choice="auto" if use_tools else "none",
                    max_completion_tokens=self.cfg.max_output,
                    **extra,
                )
            except self._sdk.BadRequestError as exc:
                if extra and re.search(r"reasoning|effort|thinking", str(exc), re.I):
                    self.no_effort = True  # a model without effort levels
                    return await call()
                raise
            if not reply.choices:
                raise ValueError("the reply has no choices")
            return reply

        reply = await _with_retries(call, self.log, self._classify)
        u = reply.usage
        details = getattr(u, "prompt_tokens_details", None) if u else None
        usage = {
            "input": (u.prompt_tokens or 0) if u else 0,
            "output": (u.completion_tokens or 0) if u else 0,
            "cached": getattr(details, "cached_tokens", 0) or 0,
        }
        choice = reply.choices[0]
        message = choice.message.model_dump(exclude_none=True)
        text = re.sub(r"<think>.*?(</think>|$)", "", message.get("content") or "", flags=re.S).strip()
        raw = [c for c in message.get("tool_calls") or [] if c.get("function")]
        if choice.finish_reason == "content_filter":
            return Turn(text, [], "refusal", usage)
        if choice.finish_reason == "length" and raw:
            return Turn(text, [], "length", usage)
        if raw:
            calls = []
            for c in raw:
                args, error = {}, ""
                try:
                    args = json.loads(c["function"].get("arguments") or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("not a JSON object")
                except ValueError as exc:
                    args, error = {}, f"the arguments are not valid JSON ({exc}); send the call again"
                    c["function"]["arguments"] = "{}"
                calls.append(Call(c["id"], c["function"]["name"], args, error))
            self.messages.append(message)
            return Turn(text, calls, "tools", usage)
        if text:
            self.messages.append(message)
        return Turn(text, [], "length" if choice.finish_reason == "length" else "end", usage)


def make_chat(cfg: Settings, system: str, tools: list[dict[str, Any]], effort: str, log: Any) -> Any:
    """Returns the conversation class that fits the declared model."""
    kind = ClaudeChat if "claude" in cfg.model.lower() else OpenAIChat
    return kind(cfg, system, tools, effort, log)
