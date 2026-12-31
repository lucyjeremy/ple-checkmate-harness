"""Draws docs/figures/architecture.png (figure 1 of the writeup)."""

import pathlib

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

INK, MUTED, BLUE, PALE, GREY = "#191919", "#666666", "#257de0", "#e8f1fc", "#f2f2f2"

fig, ax = plt.subplots(figsize=(12, 5.4), dpi=200)
ax.set_xlim(0, 120)
ax.set_ylim(0, 54)
ax.axis("off")


def box(x, y, w, h, title, body, model=True):
    face, edge = (PALE, BLUE) if model else (GREY, "#b5b5b5")
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=1", fc=face, ec=edge, lw=1.3))
    ax.text(x + w / 2, y + h - 2.6, title, ha="center", va="center", fontsize=11, color=INK, weight="bold")
    ax.text(x + w / 2, y + (h - 4.4) / 2, body, ha="center", va="center", fontsize=8.6, color=MUTED, linespacing=1.35)


def arrow(a, b, text="", at=None, bend=0.0):
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle="-|>", mutation_scale=12, color=INK, lw=1.2,
                                 connectionstyle=f"arc3,rad={bend}", shrinkA=0, shrinkB=0))
    if text:
        ax.text(*at, text, fontsize=8.4, color=INK, ha="center", va="center", linespacing=1.3)


box(1, 31, 17, 15, "Survey", "files, libraries,\napplication tools", model=False)
box(25, 31, 20, 15, "Solver", "keeps a requirement\nregister on disk;\nwrites the files")
box(54, 31, 19, 15, "Gate", "every file exists,\nopens and holds\nno errors", model=False)
box(82, 38.5, 36, 9.5, "Reviewer A: compliance", "recomputes every requirement")
box(82, 27, 36, 9.5, "Reviewer B: judgement", "re-reads the project record")
box(25, 5, 48, 12, "Snapshots", "each accepted state is saved; a round that is cut off,\nor a reviewer that changes a file, is rolled back", model=False)
box(82, 5, 36, 12, "Done", "files and final message", model=False)

arrow((18, 38.5), (25, 38.5))
arrow((45, 41), (54, 41), "finish", (49.5, 43))
arrow((54, 35), (45, 35), "problems", (49.5, 33))
arrow((73, 41.5), (82, 43), "files,\nsummary", (77.3, 46))
arrow((73, 36), (82, 32))
arrow((82, 28.5), (38, 31), "findings with evidence: fix what the sources confirm,\n"
      "then lower the cost once, if no hard limit is broken", (60, 21.4), bend=-0.16)
arrow((30, 31), (30, 17))
arrow((100, 27), (100, 17), "no serious\nfinding left", (108.5, 22))
ax.text(1, 51.5, "The engineer who did the work does not sign it off", fontsize=14, color=INK, weight="bold", va="center")
ax.text(1, 1.2, "Blue: a model with its own context.  Grey: plain code.  Reviewers see the files and the solver's short answers to "
        "earlier findings, not its reasoning.",
        fontsize=9, color=MUTED, va="center")
out = pathlib.Path(__file__).resolve().parent.parent / "docs" / "figures" / "architecture.png"
fig.savefig(out, bbox_inches="tight", pad_inches=0.15, facecolor="white")
print(out)
