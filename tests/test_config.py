import pytest

from ple.config import LONG_PROMPT, Settings, usd


def test_prices_step_up_with_long_prompts():
    assert usd("claude-opus-5-6", 1_000_000, 100_000, 900_000) == pytest.approx(0.4 + 2.0 + 0.18)
    assert usd("claude-haiku-5-5", 100_000, 1_000, 90_000) == pytest.approx(0.001 + 0.0005 + 0.0009)
    assert usd("claude-haiku-5-5", 100_001, 0, 0) == pytest.approx(0.0500005)
    assert usd("unknown", 10, 10, 0) == 0


@pytest.mark.parametrize("model, at", [("claude-opus-5-6", 200_000), ("claude-haiku-5-5", 75_000), ("gpt-oss-120b", 78_643)])
def test_context_stays_on_the_cheap_side(monkeypatch, model, at):
    monkeypatch.setenv("MODEL_NAME", model)
    monkeypatch.delenv("COMPACT_AT_TOKENS", raising=False)
    cfg = Settings.from_env()
    assert cfg.compact_at == at and cfg.compact_at < LONG_PROMPT.get(model, (10**9,))[0]
