<!-- DRAFT for the Kaggle Writeup (limit: 2,000 words). Every [[...]] waits for a real run. Do not fill one with an
estimate: judges re-score artifacts/. Delete this comment before submitting. -->

# Checkmate Engineer: the engineer who did the work does not sign it off

**Repository:** https://github.com/lucyjeremy/ple-checkmate-harness
**Commit:** [[40-character SHA of the final commit]]
**Stage 2 model:** `google-cloud/claude-opus-5-6`
**Dev artifacts made with:** [[model, judge model, commit]]

**Headline:** [[one sentence: score with and without independent review, and what it cost]]

## 1. The problem is checking, not solving

The PLE paper contains a telling pair of numbers. On constraint-graded design tasks, Claude Opus 5.5 satisfies 91% of
the constraints, yet only 41% of its deliverables pass every *hard* one. The score is `0.4 p + 0.6 G O'`, and `G` is
zero as soon as one hard constraint fails, so one missed clause among thirty costs more than half of the credit.

Engineering offices met this problem long ago. Their answer is not a better engineer but a second one: the person who
did the work does not check it. We built the harness around that rule.

![Architecture](figures/architecture.png)

1. **Survey** (code). Files, libraries and application tools are listed once.
2. **Solve.** One agent reads the project and keeps a register of requirements on disk: id, exact number, source,
   hard or soft, how it will be verified.
3. **Gate** (code). Each deliverable must exist, open as its extension promises, and hold no error cells.
4. **Review.** Two reviewers start from empty contexts. They get the assignment, the sources, the finished files and
   the author's short summary, but none of the author's reasoning. One recomputes requirements; the other re-reads the
   record like a licensed reviewer. A finding needs evidence, and says whether the project itself settles the point.
   Later rounds use the first reviewer only.
5. **Fix.** The solver tests each finding against the sources first, because reviewers are also wrong sometimes. It
   answers each one in a line, which the next reviewer reads. A question that nothing in the project settles is no
   reason for a redesign: the author is told to disclose which reading was used and what the other would change. After
   the first round, such a question, once disclosed, starts a round of its own only if it could be a hard violation.
6. **Optimise.** Once a review shows no hard violation and the other findings are dealt with, the agent lowers cost.
   Room for another review is kept back, because the result is reviewed again.

Every accepted state is saved in the task container, and a round that runs out of time is undone. The design from
before the optimisation is kept as well. The harness goes back to it if a review shows that the optimised design breaks
a hard requirement and the repair fails, or if no review of that design comes back.

## 2. A task, step by step: agent against licensed engineer

[[One dev task from the transcripts: what a licensed engineer does first, what the agent did, where its reasoning held,
where it took a shortcut, and which reviewer finding changed the result. Quote numbers from the run.]]

## 3. What failed, and what we learned

![Failure breakdown](figures/failure_breakdown.png)

[[Failure classes on the 29 dev tasks from docs/results.md, with two or three concrete cases.]]

Three problems we dealt with before spending anything on model calls. The first came out of a test; the other two came
from reading the API's rules and our own code, and are now covered by tests against a strict scripted model:

- **Drawings without words.** The serve container has no fonts. The DXF renderer did not fail: it drew every line and
  silently left out every label. An agent would have reasoned about a drawing with no callouts. The bundle now loads
  its own fonts, and CI checks this inside the official image.
- **Compaction and signed reasoning.** Claude's reasoning blocks are valid only in the exact history that produced
  them, so trimming old tool results breaks the next request. We replace a long conversation with the agent's notes
  plus its on-disk register, and never edit it.
- **One refused option can end a six-hour task.** The harness gives up optional request settings one at a time
  instead of failing.

### Ablations

| Configuration | Tasks | Mean score | USD per task |
|---|--:|--:|--:|
| Solver only (`MAX_REVIEW_ROUNDS=0`) | [[n]] | [[score]] | [[usd]] |
| + review and fix (`OPTIMISE=0`) | [[n]] | [[score]] | [[usd]] |
| + optimise (submitted) | [[n]] | [[score]] | [[usd]] |

[[What the table shows, including anything that did not help.]]

## 4. Across models

The harness speaks Anthropic Messages and OpenAI Chat Completions, so changing model means changing one line.

| Model | Tasks | Mean score | USD per task | Review findings confirmed |
|---|--:|--:|--:|--:|
| [[model A]] | [[n]] | [[score]] | [[usd]] | [[share]] |
| [[model B, another family]] | [[n]] | [[score]] | [[usd]] | [[share]] |

[[Which stage helps both, and which helps only one.]]

## 5. Score against compute

![Score against cost](figures/score_vs_cost.png)

[[Where the curve flattens, and the estimated headroom.]] Two design choices keep cost down. Cached re-reads count
towards the 100M-token cap, so the context is held near 200K tokens and reset from notes. Trivial tasks skip review.

## 6. Limits

- A reviewer that runs on the author's model shares its blind spots; fresh context removes anchoring, not ignorance.
- [[Hardware or budget limits: tasks not run.]]
- Unit tests and `kit check` use a scripted model. They show that the harness runs, not that it engineers well.
