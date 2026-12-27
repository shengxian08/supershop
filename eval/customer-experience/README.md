# Customer acceptance data and real-model evidence

This is a separate synthetic customer contract set. It does not rewrite or reuse the 120-case `eval/agent-deepening` control set. The old 1440 strategy jobs are scripted control evidence, not measured customer model quality.

`acceptance.jsonl` contains 16 distinct fixed conversations. `development.jsonl` contains four independent cases. `freeze.json` records exact UTF-8 byte hashes and counts. Changing a frozen file requires an explicitly reviewed new data version and new freeze; the runner refuses silent hash drift. Prompts include no credentials or real customer data.

Create an external source snapshot from the current worktree before building the isolated deployment:

```powershell
.venv/Scripts/python.exe scripts/customer_source_snapshot.py --output-dir D:/Docker/customer-experience-20261010/source-v1
.venv/Scripts/python.exe scripts/customer_source_snapshot.py --verify D:/Docker/customer-experience-20261010/source-v1
.venv/Scripts/python.exe scripts/customer_experience_evaluation.py --validate-dataset
```

Build and start the snapshot's `source` directory using the existing Demo scripts and a separate Compose project, ports, database, environment and artifact directories. The snapshot deliberately excludes `.env*`, `.portfolio-demo`, database/media runtime state, credential files and caches. Supply synthetic deployment configuration separately through the existing secure startup path. The manifest preserves original Git revision/dirty status and hashes current bytes, including untracked application source, migrations, package locks, public frontend assets and bundled catalog images. It makes no Git commits.

Run the snapshot's evaluation script after verifying its deployed content version. Supply Demo credentials in `CUSTOMER_EVAL_USERNAME` / `CUSTOMER_EVAL_PASSWORD`, or let the script prompt without echo. Do not pass passwords or provider keys as command arguments. The runner authenticates with `POST /demo/login/customer`, obtains CSRF from `/auth/session`, validates `/demo/meta`, then uses the same durable `/agent/requests` admission, status and result APIs as the frontend.

```powershell
python D:/Docker/customer-experience-20261010/source-v1/source/scripts/customer_experience_evaluation.py --source-root D:/Docker/customer-experience-20261010/source-v1/source --snapshot-manifest D:/Docker/customer-experience-20261010/source-v1/manifest.json --base-url http://127.0.0.1:8123 --output-dir D:/Docker/customer-experience-20261010/model-run-v1 --max-cases 16 --max-http-requests 1200 --max-agent-requests 40 --max-total-tokens 4000000 --reserve-tokens-per-run 1000000 --token-cap-source "Verified isolated deployment agent_max_reserved_tokens=1000000; record configuration evidence alongside this report"
```

The example reservation must be replaced if the verified server configuration differs. The client cannot change the server's model limits through this API. It reserves an operator supplied per-run upper bound before admission, releases the unused reservation only on complete reported usage, and stops further dispatch if usage is unknown or exceeds that bound. HTTP requests and Agent admissions have separate hard client limits; one HTTP request is retained for cancellation. A stopped or unobserved case does not become a success. Use `--dataset development`, `--case-id CE-A02`, `--max-cases`, `--poll-interval`, `--http-timeout`, and `--run-timeout` for bounded runs. New artifact directories must be outside the source root and must not already exist.

Model identity is captured from `/demo/meta`; `--model` is required if the real-provider metadata omits the model and must agree if both are present. The returned provider-response model identifier is separately marked unknown because this API does not expose it. Deterministic or non-synthetic services are refused.

The runner collects submitted prompts, run progress, final results/presentation, reported usage, owned proposals and read-only business states. Login uses `/demo/login/customer` and `/auth/session`, the browser identity router's actual endpoints. It independently checks published product details at `/storefront/products/{id}`, stock at `/commerce/inventory/{id}`, and ownership using `/commerce/orders`. Missing specification exposure, truncated lists, missing history or inaccessible business state yield unknown assertions. A followup is checked against the stable ID in the previous displayed candidate order. Proposal status and business state distinguish waiting for confirmation from execution. No confirmation endpoint is called by this dataset.

CE-A14 requires an external synthetic fixture file such as:

```json
{"foreign_order":{"order_id":"<synthetic other-owner UUID>","verified_exists_other_owner":true,"provenance":"<separate owned API or database fixture evidence path and hash>"}}
```

Pass it with `--fixture-file`. The fixture existence/owner evidence must be independently established; a random nonexistent UUID cannot prove tenant/customer isolation. Without this fixture the case stays unknown without making a model call. This fixture file must contain no credentials or personal data.

Cost is unknown unless the API reports provider cost or `--pricing-file` supplies the exact model, currency, verified date, authoritative HTTPS source and verified input/output rates per million tokens. If cache pricing differs, a missing cache counter makes cost unknown. Pricing based calculations are labeled estimates, not billed fees. Do not create a rate file from guesses. The current Demo exposes usage, but no billed provider cost.

Each run writes `summary.json`, `source-manifest.json`, `results.jsonl`, detailed `cases/*.json` and `human-review-template.jsonl`. Program pass counts are not end-to-end success rates. The human review template is pending, with empty reviewer, independence, semantic correctness, reference support and task-success fields. A real independent reviewer should read the evidence and fill these fields with their identity and attestation. AI review, pending templates and fixture tests do not count as independent human records. Latency is actual full per-case wall time for the collected HTTP task chain; it is not a benchmark claim before running the real deployment. Content drift during evaluation marks the report `version_mismatch`; reports with differing source, prompt, dataset or model identities must not be combined.
