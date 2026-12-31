"""The analysis reads run folders laid out like eval/run.py's (made-up numbers)."""

import json

from scripts import analyse_runs


def test_report_and_figures(tmp_path):
    run = tmp_path / "run"
    agent = run / "attempt1/a__x/agent"
    agent.mkdir(parents=True)
    old = [{"ev": "draft", "files": ["f"]}, {"ev": "review", "findings": [{}]}, {"ev": "round", "kept": True}]
    new = [{"ev": "review", "findings": [{"basis": "open"}]}, {"ev": "round", "kept": False, "answers": "1: kept"}]
    lines = old + new
    (agent / "h.txt").write_text("\n".join("[12:00] harness: PLE " + json.dumps(e) for e in lines) + "\nPLE {cut", "utf-8")
    tokens = {"input": 1_000_000, "cache": 900_000, "output": 100_000}
    tasks = [
        {"id": "a", "score": 0.95, "measured": True, "seconds": 600, "trial": "attempt1/a__x", "tokens": tokens},
        {"id": "b", "score": 0.0, "measured": True, "seconds": 60, "trial": "", "tokens": None},
        {"id": "c", "score": 0.0, "measured": False, "seconds": None, "trial": "", "tokens": None},
    ]
    (run / "results.json").write_text(json.dumps({"model": "google-cloud/claude-opus-5-6", "score": 0.317, "tasks": tasks}))
    analyse_runs.main([f"full={run}", "--out", str(tmp_path / "docs")])
    text = (tmp_path / "docs/results.md").read_text("utf-8")
    assert "| a | 0.950 | 2.58 | 10 | 2 | 1 | solved (>= 0.9) |" in text  # 0.1*4 + 0.9*0.2 + 0.1*20
    assert "delivered, scored 0" in text and "not measured" in text and "2/3" in text
    assert (tmp_path / "docs/figures/score_vs_cost.png").stat().st_size > 5000
    assert (tmp_path / "docs/figures/failure_breakdown.png").exists()
