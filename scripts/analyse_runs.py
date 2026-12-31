"""Turns real `eval/run.py` runs into the writeup's table and figures.

    python scripts/analyse_runs.py full=../ple/runs/a no-review=../ple/runs/b [--labels docs/failure_labels.csv]

Each argument is `label=run directory`. Every number comes from the run's
`results.json` and from the `PLE {...}` lines the harness logs; there is no
fallback data. Failure classes are assigned by rule, and `--labels` (task,class)
overrides them with a class someone assigned after reading the grader's output.
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import pathlib
import sys
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ple.config import PRICES  # noqa: E402

INK, MUTED, GRID = "#191919", "#666666", "#e4e4e4"
SERIES = ("#257de0", "#f47230", "#00b894")  # validated for all pairs; more runs than that share the first


def events(run: pathlib.Path, trial: str) -> list[dict[str, Any]]:
    """Reads the harness's own events from a trial's protocol transcript."""
    found: list[dict[str, Any]] = []
    for path in sorted((run / trial / "agent").glob("*.txt")) if trial else []:
        for line in path.read_text("utf-8", "replace").splitlines():
            _, mark, rest = line.partition("PLE {")
            if mark:
                try:
                    found.append(json.loads("{" + rest))
                except ValueError:
                    continue  # a line the evaluator cut
    return found


def cost_of(tokens: dict[str, Any] | None, model: str, log: list[dict[str, Any]]) -> float | None:
    """The harness's own sum over calls; else an estimate from the run's token totals."""
    logged = [e["usd"] for e in log if e.get("usd")]
    if logged:
        return logged[-1]
    name = model.split("/")[-1]
    if not tokens or name not in PRICES:
        return None
    rates = PRICES[name]
    hit = tokens.get("cache") or 0
    return (((tokens.get("input") or 0) - hit) * rates[0] + hit * rates[2] + (tokens.get("output") or 0) * rates[1]) / 1e6


def classify(row: dict[str, Any], log: list[dict[str, Any]]) -> str:
    if not row.get("measured"):
        return "not measured"
    if row["score"] >= 0.9:
        return "solved (>= 0.9)"
    drafts = [e for e in log if e["ev"] == "draft"]
    if drafts and not drafts[-1].get("files"):
        return "no deliverable"
    if any(e["ev"] == "model_failure" for e in log):
        return "model call failed"
    if row["score"] == 0:
        return "delivered, scored 0"
    if row["score"] <= 0.4:
        return "weak (<= 0.4)"
    return "partial (0.4 - 0.9)"


def load(label: str, folder: str, labels: dict[str, str]) -> dict[str, Any]:
    run = pathlib.Path(folder)
    data = json.loads((run / "results.json").read_text("utf-8"))
    rows = []
    for t in data["tasks"]:
        log = events(run, t.get("trial") or "")
        rows.append({
            "id": t["id"], "score": t["score"], "minutes": (t.get("seconds") or 0) / 60,
            "usd": cost_of(t.get("tokens"), data["model"], log), "class": labels.get(t["id"]) or classify(t, log),
            "rounds": sum(e["ev"] == "round" and bool(e.get("kept")) for e in log),
            "findings": sum(len(e.get("findings") or []) for e in log if e["ev"] == "review"),
            "measured": bool(t.get("measured")),
        })
    return {"label": label, "model": data["model"], "judge": data.get("judge_model"), "score": data["score"], "rows": rows}


def style(ax: Any) -> None:
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=MUTED, length=0, labelsize=10)
    ax.set_axisbelow(True)


def score_vs_cost(runs: list[dict[str, Any]], out: pathlib.Path) -> bool:
    import matplotlib.pyplot as plt

    points = []
    for r in runs:
        priced = [x["usd"] for x in r["rows"] if x["usd"] is not None]
        if priced:
            points.append((sum(priced) / len(priced), r["score"], r["label"], r["model"].split("/")[-1], len(r["rows"])))
    if not points:
        return False
    models = list(dict.fromkeys(p[3] for p in points))
    fig, ax = plt.subplots(figsize=(8, 5), dpi=200)
    for k, model in enumerate(models):
        mine = [p for p in points if p[3] == model]
        colour = SERIES[k] if len(models) <= len(SERIES) else SERIES[0]
        ax.scatter([p[0] for p in mine], [p[1] for p in mine], s=80, color=colour, edgecolor="white", linewidth=1.5,
                   label=model, zorder=3)
    for x, y, label, model, n in points:
        ax.annotate(f"{label} (n={n})", (x, y), xytext=(8, 6), textcoords="offset points", fontsize=9, color=INK)
    style(ax)
    ax.grid(color=GRID, linewidth=0.8)
    ax.set_xlim(0, max(p[0] for p in points) * 1.3)
    ax.set_ylim(0, 1)
    ax.set_xlabel("Mean cost per task, USD at the locked competition prices", color=MUTED)
    ax.set_ylabel("Mean dev-set score", color=MUTED)
    ax.set_title("Dev-set score against cost", loc="left", color=INK, fontsize=13)
    if len(models) > 1:
        ax.legend(frameon=False, labelcolor=INK, fontsize=9, loc="lower right")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)
    return True


def failure_breakdown(run: dict[str, Any], out: pathlib.Path) -> None:
    import matplotlib.pyplot as plt

    count = collections.Counter(r["class"] for r in run["rows"]).most_common()[::-1]
    fig, ax = plt.subplots(figsize=(8, 0.5 * len(count) + 1.6), dpi=200)
    ax.barh([c[0] for c in count], [c[1] for c in count], height=0.6, color=SERIES[0])
    for i, (_, n) in enumerate(count):
        ax.text(n + 0.15, i, str(n), va="center", color=INK, fontsize=10)
    style(ax)
    ax.set_xticks([])
    ax.spines["bottom"].set_visible(False)
    ax.set_title(f"How the {len(run['rows'])} dev tasks ended ({run['label']})", loc="left", color=INK, fontsize=13)
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def table(runs: list[dict[str, Any]]) -> str:
    out = ["# Dev-set results", "", "Generated by `scripts/analyse_runs.py`. Do not edit by hand.", ""]
    out += ["| Run | Model | Judge | Tasks measured | Mean score | Mean USD per task | Mean minutes |", "|---|---|---|--:|--:|--:|--:|"]
    for r in runs:
        rows = r["rows"]
        priced = [x["usd"] for x in rows if x["usd"] is not None]
        usd = f"{sum(priced) / len(priced):.2f}" if priced else "n/a"
        out.append(
            f"| {r['label']} | {r['model']} | {r['judge']} | {sum(x['measured'] for x in rows)}/{len(rows)} |"
            f" {r['score']:.3f} | {usd} | {sum(x['minutes'] for x in rows) / len(rows):.0f} |"
        )
    for r in runs:
        out += ["", f"## {r['label']}", "", "| Task | Score | USD | Minutes | Findings | Rounds kept | Outcome |", "|---|--:|--:|--:|--:|--:|---|"]
        for x in sorted(r["rows"], key=lambda x: x["score"]):
            usd = "n/a" if x["usd"] is None else f"{x['usd']:.2f}"
            out.append(
                f"| {x['id']} | {x['score']:.3f} | {usd} | {x['minutes']:.0f} | {x['findings']} | {x['rounds']} | {x['class']} |"
            )
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> None:
    import matplotlib

    matplotlib.use("Agg")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+", metavar="label=dir")
    ap.add_argument("--labels", help="CSV with the columns task,class")
    ap.add_argument("--out", default=str(ROOT / "docs"))
    a = ap.parse_args(argv)
    labels = {}
    if a.labels:
        with open(a.labels, newline="", encoding="utf-8") as fh:
            labels = {r["task"]: r["class"] for r in csv.DictReader(fh)}
    runs = [load(*r.split("=", 1), labels) for r in a.runs]
    out = pathlib.Path(a.out)
    (out / "figures").mkdir(parents=True, exist_ok=True)
    (out / "results.md").write_text(table(runs), encoding="utf-8", newline="\n")
    if not score_vs_cost(runs, out / "figures" / "score_vs_cost.png"):
        print("no token counts in these runs: score_vs_cost.png was not drawn")
    failure_breakdown(runs[0], out / "figures" / "failure_breakdown.png")
    print(f"wrote {out / 'results.md'} and the figures beside it")


if __name__ == "__main__":
    main()
