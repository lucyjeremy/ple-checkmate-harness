"""Settings, read once from the environment (submission.yaml `env` or the shell)."""

from __future__ import annotations

import dataclasses
import os

# Locked competition prices, USD per 1M tokens: (input, output, cached input).
PRICES = {
    "gemini-4-carbon": (4.00, 20.00, 0.20),
    "gemini-4-neon": (3.00, 15.00, 0.15),
    "gemini-4-hydrogen": (1.50, 7.50, 0.075),
    "gemini-4-argon": (4.00, 20.00, 0.20),
    "gemini-helium": (1.50, 7.50, 0.075),
    "gemini-3.8-flash": (1.50, 7.50, 0.15),
    "gemini-3.1-pro-preview": (2.00, 12.00, 0.20),
    "gemma-4-26b": (0.15, 0.60, 0.015),
    "claude-opus-5-6": (4.00, 20.00, 0.20),
    "claude-sonnet-5-6": (2.00, 10.00, 0.10),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "gpt-oss-120b": (0.09, 0.36, 0.09),
    "glm-5.2": (1.40, 4.40, 0.14),
    "llama-4-maverick": (0.35, 1.15, 0.35),
    # Not sponsored: a cheap model for local runs, at Anthropic's list price.
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
# Models whose rates rise with the prompt: (prompt tokens, rates above that).
LONG_PROMPT = {
    "gemini-3.1-pro-preview": (200_000, (4.00, 18.00, 0.40)),
    "claude-haiku-5-5": (100_000, (0.50, 2.50, 0.05)),
}

# Context windows (tokens) for models smaller than 1M.
WINDOWS = {
    "gpt-oss-120b": 131_072,
    "glm-5.2": 200_000,
    "gemma-4-26b": 256_000,
}
TEXT_ONLY = ("gpt-oss", "glm")


def usd(model: str, prompt: int, output: int, cached: int) -> float:
    """Cost of one call. Cache writes count as plain input, as in the competition."""
    rates = PRICES.get(model, (0.0, 0.0, 0.0))
    limit, long_rates = LONG_PROMPT.get(model, (None, rates))
    if limit is not None and prompt > limit:
        rates = long_rates
    return ((prompt - cached) * rates[0] + output * rates[1] + cached * rates[2]) / 1e6


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name) or default)


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name) or default)


@dataclasses.dataclass(frozen=True)
class Settings:
    model: str
    effort: str
    review_effort: str
    max_output: int
    window: int
    compact_at: int
    vision: bool
    cache_ttl: str
    # Whole-task fences. The evaluator allows 100M tokens (cached reads count).
    token_cap: int
    usd_cap: float  # 0: no limit. For dev runs on your own money.
    sec_cap: int  # 0: the task's own limit. For dev runs on a deadline.
    solve_token_share: float
    review_token_cap: int
    solve_time_share: float
    max_review_rounds: int
    reviewers: int
    optimise: bool

    @classmethod
    def from_env(cls) -> "Settings":
        model = os.environ.get("MODEL_NAME", "claude-opus-5-6")
        low = model.lower()
        window = WINDOWS.get(low, 1_000_000)
        top = "max" if ("claude" in low or "glm" in low) else "high"
        if low in ("gemini-4-neon", "gemini-4-hydrogen", "gemini-helium"):
            top = "xhigh"
        effort = os.environ.get("EFFORT") or top
        compact_at = min(200_000, int(window * 0.6))
        if low in LONG_PROMPT:  # stay on the cheaper rates
            compact_at = min(compact_at, int(LONG_PROMPT[low][0] * 0.75))
        return cls(
            model=model,
            effort=effort,
            review_effort=os.environ.get("REVIEW_EFFORT") or effort,
            # Claude streams, so it can use the full 128K; the other route is
            # non-streaming, where some Gemini models stop at 32K.
            max_output=_int("MAX_OUTPUT_TOKENS", 128_000 if "claude" in low else 32_000),
            window=window,
            # Every turn re-reads the context and the cap counts cached reads, so a
            # compact context buys more turns than a large one.
            compact_at=_int("COMPACT_AT_TOKENS", compact_at),
            vision=not any(t in low for t in TEXT_ONLY),
            cache_ttl=os.environ.get("CACHE_TTL") or "1h",
            token_cap=_int("TASK_TOKEN_CAP", 92_000_000),
            usd_cap=_float("TASK_USD_CAP", 0.0),
            sec_cap=_int("TASK_SEC_CAP", 0),
            solve_token_share=_float("SOLVE_TOKEN_SHARE", 0.5),
            review_token_cap=_int("REVIEW_TOKEN_CAP", 9_000_000),
            solve_time_share=_float("SOLVE_TIME_SHARE", 0.55),
            max_review_rounds=_int("MAX_REVIEW_ROUNDS", 4),
            reviewers=_int("REVIEWERS", 2),
            optimise=(os.environ.get("OPTIMISE") or "1") != "0",
        )
