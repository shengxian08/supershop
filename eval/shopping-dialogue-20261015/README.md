# Shopping dialogue evaluation — frozen 2026-10-15

The development dataset contains eight chains and 31 turns, including two
eight-turn conversations. It includes the user's original three-turn exchange
verbatim. The acceptance dataset contains twenty separately worded chains and
51 turns. It was authored before model replay, independently of generated answers.
Acceptance categories cover office relevance, explanation continuity, local
replacement and exclusions, budget revisions and removal, comparison/selection
identity, missing hard specifications, and requested count/card persistence.

Freeze both JSON files before the first baseline or candidate replay. Record the
SHA-256 of their exact bytes in external evidence. Do not edit acceptance prompts
or expectations in response to replay failures, use acceptance as a debugging set,
or copy its wording into runtime prompts. Keep every attempt in a new output
directory. If a fixture is demonstrably invalid, preserve its original hash,
failure and reason, and obtain a new independent frozen set for a later version.

Run the harness from the candidate workspace. Credentials come from
`CUSTOMER_EVAL_USERNAME` (default `linxiao`) and `CUSTOMER_EVAL_PASSWORD`; without
the password environment variable it prompts using `getpass`. It accepts no
provider credentials or password command-line flag. Start the isolated synthetic
Demo separately. The harness only admits explicit `http://127.0.0.1:PORT` origins,
rejects port 8002, and verifies that Demo metadata identifies a real model with
synthetic data. Every dispatched turn requests `reasoning_effort=high` using
DemoApi's existing durable replay body. It never launches a model service itself.

```powershell
python scripts/shopping_dialogue_evaluation.py `
  --base-url http://127.0.0.1:8123 `
  --dataset development --variant candidate `
  --output-dir D:/Docker/shopping-dialogue-20261015/replay-dev-01
```

For one development chain add `--case-id dev-original-office`. Repeat the flag
for multiple exact IDs; unknown IDs fail before login. Default bounds are 2,500
HTTP requests, 48 model requests, 3,000,000 reported total tokens with a 150,000
token reservation per run, and 180 seconds per run. A full 51-turn acceptance
replay requires an explicit `--max-agent-requests 51` or selected bounded batches.
These are admission/accounting bounds inherited from DemoApi, not a provider-side
token limit. Unknown token usage stops further dispatch; excess observed use is
recorded and stops dispatch. Budget exhaustion, timeouts, errors and partial
observation remain failures with their raw run evidence, never zero usage.

For latency baseline use the same dataset and selected IDs, the same model and
effort, and a separately isolated service running the frozen baseline code:

```powershell
python scripts/shopping_dialogue_evaluation.py `
  --base-url http://127.0.0.1:8124 `
  --dataset development --variant baseline `
  --source-root D:/Docker/shopping-dialogue-20261015/baseline-source `
  --dataset-root D:/电商系统/.worktrees/shopping-dialogue-20261015 `
  --output-dir D:/Docker/shopping-dialogue-20261015/replay-baseline-01
```

Baseline mode retains existing safety, business-state, constraint and refresh
observations without requiring the new recommendation array, intent taxonomy,
or display mode. It records baseline answers unchanged. Candidate mode enforces
the new fields. Candidate replay may add `--baseline-summary PATH/summary.json`;
comparison requires the same frozen dataset, cases, scenarios, effort and model,
and fully successful completed chains on both sides. It reports median total
model-turn latency per scenario and the required ratio at most 1.20. Chain wall
time also appears separately. The same cases do not imply statistical certainty;
report sample counts and preserve raw per-turn latency before interpreting it.

Every output includes the source manifest before/after, harness hash, dataset
hash and exact frozen dataset, complete independently read public product facts,
per-turn request/run/progress/usage/timing, paginated execution steps, proposals,
full cart and all owned order/aftersale page/detail snapshots, refresh history,
hard assertions and aggregate case/scenario outcomes. No status-only business
fingerprint is used. Missing observations fail the applicable check. The source
manifest includes dirty/untracked code; a changed source hash prevents success.
The output directory must be outside the source root and must not already exist.
Cookies, CSRF and named credentials are sanitized before persistence/printing.

Hard grading verifies nonempty per-product reasons and fact references resolving
to the independently read correct product/value, ordered IDs/cards/body names,
explicit counts, verified hard conditions, source continuity on explanations,
absence of new directory searches for explanation, local replacement preserving
the other positions, comparison and selection identities, no certification of
unknown hard specifications, read tools only, no proposals, exact full business
state equality, and exact persisted answer/presentation after refresh.

Recommendations and revisions use the numbered product rows to check text order;
introductory aliases do not establish list order. Explanations preserve the saved
recommendation IDs, source run and referenced fact snapshot without emitting new
product-search cards. Explanatory prose may use aliases or focus on the selected
item, so it is not required to repeat every full name as a numbered list. An
explicit TaskFact product ID establishes identity; legacy snapshots without that
field continue to resolve by subject. A conflicting explicit ID cannot fall back
to the subject to pass evidence checks.

Detail requests resolve the referenced position against the single actual
`product_detail` block. Merely viewing an item need not change selection metadata;
any nonnull selection must agree, and explicit “我选/我选择” language also requires
that metadata. A stale selected ID alone cannot pass without the correct detail.

These are mechanical checks. A name appearing in answer text does not prove the
reason is useful; a valid fact reference does not prove the prose faithfully
explains it. Each turn retains separate semantic criteria. AI semantic review
and human semantic review stay `pending` until reviewers independently assess
relevance, grounded claims, natural explanations, unsupported personalization,
all hard requirements, identity, and response quality. Never infer either review
from JSON shape, keywords, cards, or hard-check success. Store each review as a
new external artifact linked to dataset/source hashes and exact run IDs; retain
the raw replay. Final acceptance requires at least 18/20 complete chains passing
semantic review and no critical fact, identity, or hard-condition error, plus all
applicable hard checks and the latency gate. The harness always reports final
acceptance as pending semantic review rather than issuing that verdict itself.
