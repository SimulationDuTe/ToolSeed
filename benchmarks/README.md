# P0 value experiment

This directory holds the repeatable comparison required by `P0-SLIM.md` §11.2.
There are two layers:

- `value_experiment.py`: deterministic reference-agent mechanism check;
- `live_experiment.py`: real-agent A/B harness with programmatic verifiers,
  JSONL records and paired statistics.

## 1. Deterministic mechanism check

```bash
python -m benchmarks.value_experiment --repetitions 3
```

It compares a scripted reference executor solving fixed tasks from scratch (A)
with saving each procedure once and reusing it (B). It verifies accounting and
reuse mechanics; it is **not** evidence of real LLM productivity or net benefit.

## 2. Live A/B harness

```bash
python -m benchmarks.live_experiment --mode scripted --seeds 1
python -m benchmarks.live_experiment --mode command \
  --agent-command "your-agent-command" --seeds 3 \
  --out .toolseed/live-experiment/records.jsonl
```

`--mode scripted` uses an oracle runner to validate the harness (not value
evidence). `--mode command` runs an external agent for each instance and
condition.

The command receives:

- `LIVE_PROMPT_FILE` and `LIVE_PROMPT`;
- `LIVE_OUTPUT` — write the answer JSON object here;
- `LIVE_INSTANCE_ID`, `LIVE_FAMILY`, `LIVE_CONDITION`;
- `LIVE_TOOLBOX_DIR` — empty for A; a seeded ToolSeed data directory for B.

For condition B the harness seeds the ToolSeed procedures once per run, then
counts `search_performed` and `procedure_delivered` events from the data
directory. A command that never calls ToolSeed will show `adoption_rate` 0.

The harness records one JSONL row per run, including condition, instance, seed,
success, elapsed_ms, searches, deliveries, adoption, tokens (currently
`unknown`), answer and error.

### What is measured

- task success with a programmatic verifier;
- paired success difference (McNemar) and bootstrap confidence interval;
- paired time saved, with bootstrap confidence interval;
- adoption rate;
- ToolSeed search/delivery counts;
- missing token cost as `unknown`.

## 3. Retrieval baseline (`recall_baseline.py`)

Repeatable quality + latency baseline for retrieval only. It answers three
questions with fixed, reproducible inputs:

1. are the known procedures found, and at what rank;
2. are weak matches, wrong tools and unusable versions kept out;
3. how long does Core `Search.search` and one Codex Hook event take at 100,
   1000 and 5000 capabilities, and how often does the Hook give up.

Everything it creates lives under `.test-data/recall-baseline/`: temporary
SQLite libraries (deleted after the run unless `--keep-work`), and the JSON
report. It never opens the user library, never installs a harness, never calls
a model and never touches the existing test suite.

### Commands

```bash
python -m benchmarks.recall_baseline --quality-only \
  --out .test-data/recall-baseline/quality.json
python -m benchmarks.recall_baseline --sizes 100 1000 5000 --repetitions 10 \
  --out .test-data/recall-baseline/baseline.json
```

`--out` defaults to `.test-data/recall-baseline/baseline.json`. `--sizes`
accepts any list of >= 10, `--repetitions` any count >= 1, `--keep-work` keeps
the temporary libraries for inspection.

### Quality suite (28 cases)

| group | cases | what it pins down |
| --- | --- | --- |
| `transparency_en` | 4 | exact task hit and rank, Chinese query against an English entry, single weak term, unrelated query returns 0 |
| `transparency_zh` | 1 | English query against a Chinese entry |
| `alias` | 1 | alias bridge ("量子旋钮") reaches the canonical entry |
| `error_rank` | 2 | exact code ranks the specific entry first; a partial code does not match |
| `tools` | 3 | tool fit hits; right tool + unrelated task and right task + wrong tool both return 0 |
| `budget` | 4 | at most 2 cards per query, all from the fitting set; each entry still ranks first when queried alone |
| `scope_lifecycle` | 12 | project visibility, OS applicability, archived, quarantined and pending versions are visible before and invisible after the transition |
| `scope_revision` | 1 | the targeted revision is accepted as a `candidate` version with a new version id, before the pending-version retrieval check runs |

Expectations (label, order, count, version) are declared before anything is
written. Samples are then learned with `ToolSeed.toolbox_learn` and the
label -> `capability_id` / `version_id` mapping is recorded in
`quality.mapping`, so every case can be re-checked after the fact. Each record
carries `case_id`, `step`, `phase`, `query`, `expected`, `actual_order`,
`card_count`, `passed`, the request context and, for version cases,
`actual_versions`. The revision record stores the returned `status`,
`version_status`, the ready version id and the revision version id; it passes
only for `accepted`, `candidate` and a version id different from the ready
one, so the following pending-version retrieval check is known to run against
an isolated candidate.

### Corpus and timing boundaries

- Corpus: 100 / 1000 / 5000 ready capabilities, always 2 targets plus fillers.
  Every filler is a fixed ~1 KiB synthetic entry, so results are labeled
  `"synthetic": true`; `timing.corpus` records the actual count, filler count
  and average content bytes per size.
- Core: one read-only `Store` per size, timer wraps
  `Search.search(query, context)` and nothing else. Store open, corpus seeding
  and reporting are outside the measurement; SQLite reads, scoring and card
  evidence are inside it.
- Hook: a fresh state/log directory per sample, the hook is spawned as
  `node integrations/codex/src/toolseed-hook.mjs` with a single
  `UserPromptSubmit` event (task scenarios) or a `PostToolUse` error event
  (error scenario), and the timer runs from just before spawn until stdout is
  drained. It therefore includes Node and Python startup and the hook's own
  1500 ms search budget.
- Scenarios: `task_hit` (natural query), `task_miss` (unrelated query, expects
  0 cards), `error_hit` (tool hint plus structured error code).
- Sampling: 1 warmup per path x size x scenario, kept in `timing.warmups` and
  never counted as a formal sample; then `--repetitions` timed samples per
  cell. The default run is 180 samples plus 18 warmups.
- p95 uses the nearest-rank rule (`sorted[ceil(0.95 * n) - 1]`) over all formal
  samples of the cell. With 10 samples per cell the per-cell p95 equals the
  max; the aggregate rows use all 30 samples of that path and size.
- Result states are kept apart: `candidate` (cards returned), `empty` (the
  query ran and matched nothing), `unavailable` (the hook logged
  `recall_unavailable` and could not obtain a search result), `not_queried` (no
  search log, no card) and `error`. `empty` for the hook requires
  `recall_searched` with `candidate_count` 0. An empty `{}` response is
  `not_queried`, never a completed query.
- `error` also covers a hook whose stdout cannot be parsed, a hook that logged
  `workflow_error`, and a hook whose log says cards were returned while stdout
  carries no parseable card.
- `unavailable` only proves that the hook did not obtain a search result. The
  real log stage is kept as is; a latency close to the 1500 ms budget is
  described as consistent with reaching the budget, not as a confirmed
  timeout.

### Sample acceptance

`verification.coverage` checks every requested cell (`path` x `size` x
`scenario`) for exactly `--repetitions` formal samples at repetitions
`0..n-1`; warmups are checked to stay outside that set. Only requested sizes
are verified, so `--sizes 10` never reports a missing 100-entry cell.
`verification.sample_failures` then judges each formal sample:

| sample | accepted when |
| --- | --- |
| Core `task_hit` / `error_hit` | status `candidate`, exactly 1 card, and that card is the expected capability |
| Hook `task_hit` / `error_hit` | same as above; `empty` or another capability fails |
| Core `task_miss` | status `empty` after a real search, 0 cards |
| Hook `task_miss` | status `empty`, 0 cards, with `recall_searched` evidence |
| any Core sample | an execution error fails |
| any Hook sample | an execution error or `not_queried` fails |
| Hook at <= 100 entries | must complete; `unavailable` fails |
| Hook above 100 entries | `unavailable` is allowed; end-to-end latency is kept and the sample counts in the `unavailable` totals |

Every failure record carries `path`, `size`, `scenario`, `repetition`,
`expected` and `actual` (plus `status` and `elapsed_ms` when a sample exists).
A single failure still writes the full report and exits 1.

### Report

`baseline.json` contains `schema_version`, `generated_at`, `mode`, `git`
(`head`, `dirty`, `status_porcelain`), `environment`, `config` (sizes,
repetitions, warmups, hook budget, synthetic flag), `quality` (cases, passed,
failed, setup failures, label mapping), `timing` (corpus, samples, warmups,
per-cell summary, aggregate), `verification` (`coverage`, `sample_failures`,
`quality_passed`, `passed`), `error`, `notes` and `duration_ms`. Every timed
sample keeps `elapsed_ms`, `status`, `cards`, `expected_hit`, `queried` and,
for the hook, the observed log `stages`, the logged card count and an error
detail when applicable. `verification.passed` covers both the quality suite and
the formal samples.

Exit codes: 0 only when every quality case passed, setup succeeded and every
formal sample was accepted. A failed case or sample still writes the report and
exits 1. An internal exception writes the report with `error` set and exits 2.

`hit_rate` uses only the positive scenarios (`task_hit`, `error_hit`) as its
denominator; `task_miss` is verified through its 0-card rule instead.

### Reference run on this machine

Windows 11, Python 3.13, Node 22, single verified run, `--repetitions 10`
(349 s end to end, 28/28 quality cases, 18 coverage cells, 0 sample failures):

| path | entries | median | p95 | unavailable | hit rate |
| --- | --- | --- | --- | --- | --- |
| core | 100 | 91.4 ms | 132.8 ms | 0 | 20/20 |
| core | 1000 | 1372.5 ms | 1475.7 ms | 0 | 20/20 |
| core | 5000 | 6078.5 ms | 6233.9 ms | 0 | 20/20 |
| hook | 100 | 312.0 ms | 334.9 ms | 0 | 20/20 |
| hook | 1000 | 1105.9 ms | 1169.8 ms | 0 | 20/20 |
| hook | 5000 | 1568.5 ms | 1581.6 ms | 30/30 | 0/20 |

Hit rate has only `task_hit` and `error_hit` in its denominator; `task_miss`
samples are verified by their 0-card rule instead. These figures are one
machine on one day and include process startup on the hook path, so they are a
starting point, not a cross-machine comparison.

At 5000 entries every hook sample logged `recall_unavailable`: 30 of 30
attempts, 0 of 20 positive samples hit, and each sample keeps its end-to-end
`elapsed_ms` and `unavailable` status in the report. Those latencies sit next
to the hook's 1500 ms search budget, which is consistent with reaching that
budget; the log stage proves only that no search result was obtained, so the
baseline records the state rather than declaring a confirmed timeout.

### Proving the acceptance fails

Three temporary drivers (kept under `.test-data/recall-baseline/`, outside the
repo) rewrite a single produced sample after sampling and before verification;
production retrieval, the hook and any user library stay untouched. Each run
writes a full report, points at exactly the rewired sample and exits 1:

| injection | command | located failure |
| --- | --- | --- |
| searched but empty | `--sizes 100 --repetitions 2` | `hook/100/task_hit rep=1`, expected 1 expected-capability card, actual `empty`, 0 cards |
| miss returns a card | `--sizes 1000 --repetitions 1` | `core/1000/task_miss rep=0`, expected 0 cards after a real search, actual `candidate`, 1 card |
| no query at all | `--sizes 1000 --repetitions 1` | `hook/1000/task_hit rep=0`, expected a completed hook query, actual `not_queried` with no search log |

### Reuse in the next step

Step 3 runs the same two commands, with the same sizes, repetitions and
machine, before and after the change, then compares `timing.aggregate`
(median and p95 per path and size), the `unavailable` counts, `quality.passed`
and `verification.passed`. The one-second goal is a step-3 acceptance
criterion; this baseline only records the current starting point, where both
paths are already above one second from 1000 entries up.

## Pilot log (not evidence)

2026-10-17 manual pilot, 2 instances (`api_timeout_network`,
`port_conflict_old_app`), A/B with one run each using external subagents:

- A: 2/2 correct; no ToolSeed;
- B: 2/2 correct; 2/2 adopted ToolSeed (one search and one delivery each);
- task outcomes recorded with source `test_runner`;
- token cost unknown; per-run wall time not captured;
- success delta 0.

This confirms the adoption and evidence path, but the tasks are too easy and
the sample is far too small for a value claim. It is a pilot only.

## What this is not

The verifiers cover only the fixed synthetic task set. A real value claim still
requires a real AgentRunner, independent verification, pre-registered sample
size and thresholds, and token/cost accounting where available. Scripted mode
must never be reported as value evidence.

