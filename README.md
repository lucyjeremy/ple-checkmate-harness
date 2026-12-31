# Checkmate Engineer

An open agent harness for [Physical-Engineering's Last Exam](https://www.kaggle.com/competitions/physical-engineerings-last-exam) (PLE).

**Idea.** The PLE paper reports that a frontier agent satisfies 91% of the constraints on design tasks, but only 41% of
its deliverables pass *every* hard constraint, and one broken hard constraint forfeits the whole optimisation share of
the score. The bottleneck is checking, not solving. So this harness spends its budget the way an engineering office
does: the person who did the work does not sign it off.

```
survey ─► solve ─► gate ─► review ×2 (fresh contexts, read-only) ─► fix ─► optimise (once) ─► re-review ─► ... ─► done
            ▲        │                                                │
            └────────┘ files missing / broken          snapshot of every accepted state; a round that fails is undone
```

| Stage | What it does | Which failure it targets |
|---|---|---|
| **Survey** (code) | Lists files, tools, libraries and application tools once | Turns wasted on orientation |
| **Solve** | One agent with a requirement register kept on disk | Lost requirements in long contexts |
| **Gate** (code) | Opens every deliverable: exists, parses, no error cells, no missing named output | Runs that score 0 with no gradable file |
| **Review** | Two independent reviewers (compliance; engineering judgement) that see the sources and the files, not the solver's reasoning. Later reviews (compliance) also see its short answers to earlier findings | Self-confirmation, wrong clause, unit errors |
| **Fix** | The solver tests each finding against the source before acting on it. A question that the project cannot settle gets a disclosure, not a redesign, and once disclosed does not keep the loop going | False positives breaking correct work |
| **Optimise** | Once, after a review that shows no hard violation and the fixes for the rest; room is kept to review the result again, and the design from before is restored if that review fails or shows a hard violation that is not repaired | Feasible but expensive designs |

Other parts that matter:

- **Drawing tools** (`ple/docs.py`): `pdf search` returns page regions that `pdf render` takes back as a crop, so the
  model can find a callout by text and then read it at up to 860 dpi. DXF files are rendered the same way.
- **Append-only conversations** (`ple/llm.py`): signed reasoning stays valid. A long conversation is *replaced* by the
  agent's notes and its on-disk register, not edited.
- **Budget fences** (`ple/budget.py`): shares of the 6-hour limit and of the 100M-token cap for each stage, with every
  call logged with its cost at the competition's locked prices.

## Layout

| Path | |
|---|---|
| `submission.yaml`, `serve.py`, `harness.py` | Entry point and orchestration |
| `ple/` | Agent loop, model adapters (Anthropic Messages, OpenAI Chat Completions), tools, gate, prompts |
| `taskbridge.py` | Protocol client, unchanged from [google-research/ple](https://github.com/google-research/ple) (Apache-2.0) |
| `scripts/` | Dev-set runs and ablations, results table and figures |
| `docs/` | Writeup draft, figures, guide in Korean |
| `tests/` | End-to-end tests against a strict scripted model; no API key needed |

## Run it

Follow the [PLE quick start](https://github.com/google-research/ple#quick-start) for Docker, Harbor and dataset access,
clone the kit next to this repository as `ple-kit`, and put your keys in `ple-kit/local.env`. Then:

```bash
scripts/dev.sh try1      anthropic/claude-opus-5-6 wind-diaphragm-shear
scripts/dev.sh no-review anthropic/claude-opus-5-6 wind-diaphragm-shear MAX_REVIEW_ROUNDS=0
```

`dev.sh` works on a copy, so a local model or an ablation never changes `submission.yaml`. Settings are the variables
in `ple/config.py`: `EFFORT`, `REVIEW_EFFORT`, `REVIEWERS`, `MAX_REVIEW_ROUNDS` (0 turns review off), `OPTIMISE`,
`COMPACT_AT_TOKENS`. `scripts/analyse_runs.py` turns the runs into `docs/results.md` and the writeup's figures.

Tests: `python -m pytest -n 4`. CI also runs the official `kit check` in its real containers with a scripted model,
which verifies packaging and protocol, not engineering skill.

한국어 안내: [docs/GUIDE.ko.md](docs/GUIDE.ko.md)

## Status

No dev-set score is reported yet, and `artifacts/` is not committed yet. Results will appear here only from real
`eval/run.py` runs.

## License

[Apache-2.0](LICENSE)
