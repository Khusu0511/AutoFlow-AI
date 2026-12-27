# AutoFlow AI 2.0 implementation plan

**First demo target — v1.3, a local React workspace for verified invoice entry.** An operator reviews a proposed transaction. Approval produces one pending payable and a side-by-side comparison with the source invoice. A denial or a repeat of the same request leaves the ledger unchanged.

**Current milestone.** [v1.1 passed local checks](docs/v1.1.md#validation-record). [v1.2](#v12-local-run-api) is next. Keep the existing Python agent, Gemini adapter, Puppeteer service, FastAPI simulators, MySQL, PDF extraction and OCR. Build the new gateway and React application around those components.

| Release | Deliverable | Estimated developer days | Depends on |
| --- | --- | ---: | --- |
| [v1.1](#v11-verified-financial-actions) | Trustworthy results, approvals and safe retries | 4–6 | [Baseline](#baseline) |
| [v1.2](#v12-local-run-api) | Local FastAPI gateway and live events | 4–6 | v1.1 |
| [v1.3](#v13-react-studio) | React Studio with Streamlit feature parity | 7–10 | v1.2 |
| [v1.4](#v14-persistence-and-access-control) | Persistent runs, identity and permissions | 5–7 | v1.3 |
| [v1.5](#v15-isolation-and-recovery) | Isolated workers, crash recovery and queues | 6–9 | v1.4 |
| [v1.6–1.7](#v16-and-v17-domain-workflows-and-ai) | Domain workflows, retrieval, connectors, vision and replay | 10–15 | v1.5 |
| [v2.0](#v20-release) | Reproducible deployment and measured evaluation | 5–8 | v1.7 |

Budget **15–22 working days to v1.3** and **41–61 days for the full roadmap** for one developer. These are estimates. Re-estimate after v1.1 and v1.3 using actual time and defects. If time is tight, ship the local demo and defer optional capabilities. Preserve verification, approvals and regression coverage.

Use each numbered work item as a small pull request. Check it off after its tests pass. Record the commit, test command, result and any skipped cases with each release.

## Baseline

Review date **28 December 2026**. The working tree was based on `main` at `addfb94` with local edits. Preserve existing work before branching. Checked items below reflect locally tested changes. The baseline table describes the original checkout.

| Observed in this checkout | Implication for the upgrade |
| --- | --- |
| 42 offline tests passed on Python 3.14.7. Six integration tests were excluded. | Keep the offline suite as the first CI check. Collect live results separately. |
| An offline script called only `finish(done)`. The worker returned `done` and `verification_passed=true` with zero checks, even during a simulated judge outage. | A passing test suite currently permits false success. Add a regression test first. |
| [The verifier](worker/verifier.py) executes model-selected checks. [The evaluation runner](evals/run_evals.py) queries MySQL independently. | Give the running worker its own read-only verifier. Keep benchmark answers separate. |
| [The task catalog](evals/tasks.yaml) has 10 scenarios. Only T1–T7 support the scripted policy. | Report scripted and real-model coverage separately. No live benchmark result has been established. |
| [The Python context](worker/context.py) is global. [The browser service](browser/server.js) shares one page and output directory. | Use one active run across all launchers until isolation tests pass. |

### Reproduce the offline baseline

From the repository root in PowerShell with the existing virtual environment, run the following. Excluding the integration file prevents its service probes during test collection.

```powershell
git status --short --branch
git rev-parse --short HEAD
& .\.venv\Scripts\python.exe -V
node --version
$reviewTemp = Join-Path ([System.IO.Path]::GetTempPath()) ("autoflow-" + [guid]::NewGuid().ToString("N"))
& .\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --ignore=tests/test_integration.py -m "not integration" --basetemp $reviewTemp
```

- [ ] **B1. Preserve the baseline.** Record the revision and outstanding changes. Start `develop/v2` from the intended baseline once existing work is accounted for. Record Python, Node, MySQL, Tesseract and dependency versions. Add an offline test job under `.github/workflows/`.

### Establish the live baseline

- [x] **B2. Isolate the simulator.** Use a disposable test database and dedicated credentials. Confirm the running FinanceDesk process and the evaluation runner use that same database. Compose publishes MySQL on host port `3307`, while [worker/config.py](worker/config.py) defaults to `3306`. Confirm the effective settings without logging secrets.
- [x] **B3. Record live results.** The [isolated test runner](scripts/test_stack.py) starts a disposable loopback MySQL instance, generates fresh fixtures and launches the three simulators. It also checks readiness and provisions a SELECT-only verifier. Live results were collected on v1.1. The original checkout was tested offline only.

```powershell
python scripts/test_stack.py
```

See the [setup guide](docs/v1.1.md#run-the-checks) for dependencies and output paths. Direct evaluation and integration commands use reset endpoints. Keep them confined to a dedicated disposable simulator.

## v1.1 Verified financial actions

**Validated locally on 28 December 2026.** 85 offline tests, 10 live integration tests and all 7 scripted evaluation tasks passed. T8–T10 require a separate real-model evaluation. [Test record and limitations](docs/v1.1.md#validation-record)

**Outcome.** AutoFlow can show which invoice the operator selected, what the operator approved, what FinanceDesk stored and how the system checked the result.

### 1.1 Make false success impossible

- [x] Extend [tests/test_verifier_agent.py](tests/test_verifier_agent.py). Run a scripted policy that calls only `finish(done)` with a passing judge and again with a judge that raises. Assert both results are inconclusive, `verification_passed` is false and `status` cannot be `done`. Confirm the new tests fail on the baseline.
- [x] Change [worker/verifier.py](worker/verifier.py) to return a verdict, reason codes, required check count, completed check count and per-field evidence. Evaluate the rules below in order. A model judge may explain discrepancies but cannot grant a pass.
- [x] Update [worker/agent.py](worker/agent.py), [worker/cli.py](worker/cli.py) and [Streamlit](ui/streamlit_app.py) together. Add `verification_status` to `result.json`, retain `verification_passed` and the existing evidence fields, and show older reports without upgrading weak evidence to verified.

| First applicable rule | Verification result | Worker behavior |
| --- | --- | --- |
| A trusted check proves a mismatch, duplicate or prohibited state | `FAILED` | Report the differences. Stop further financial writes pending review. |
| A required check is undefined, missing, unreadable or lacks trusted source evidence | `INCONCLUSIVE` | Retry safe reads within budget. If unresolved, request review. |
| At least one mandatory check exists and every required check passed | `VERIFIED` | Permit `done` if the full requested task is complete. A judge outage alone does not invalidate complete proof. |

Keep execution status separate from verification. For the legacy CLI, an unproven completion maps to `partial`, and an unmet prerequisite maps to `blocked`. A run stopped before verification may have a null verdict. Only a completed, verified run returns exit code zero.

### 1.2 Give the application ownership of the checks

- [x] Introduce a versioned finance policy under `worker/policies/`. Resolve the requested operation and vendor from the goal and confirmed selections. Ask for clarification on ambiguous goals. An unsupported operation cannot receive a verified financial result.
- [x] In [worker/tools/control.py](worker/tools/control.py), let `set_plan` replace subgoals and optional observations only. Store mandatory requirements separately. Restrict verification to registered read-only business queries with typed parameters. Test that an empty replan or a successful health check cannot replace the invoice check.
- [x] In [worker/tools/files.py](worker/tools/files.py) and [worker/memory.py](worker/memory.py), record the source artifact ID, page, field label, raw value, normalized value and extraction method. Capture field confidence where available. Send uncertain or conflicting fields for review. A model-supplied `remember` entry alone cannot establish provenance.
- [x] Implement a separate read-only FinanceDesk adapter. Resolve the latest invoice across every portal page and record the user's selection for ties. Compare the selected source with exactly one stored row by stable business identity. Check vendor, invoice number, amount due in integer cents, ISO due date, pending state and record ID. Validate USD at extraction while the simulator supports only USD.
- [x] Preserve the current purchase request workflow with a basic check for the lowest qualifying source quote, vendor, item, quantity and stored price. Extend eligibility rules in v1.6. Keep task-specific checks out of the generic agent loop.

**Reference case from [the seed data](env/seed.py).** Acme Supplies invoice `INV-0412` shows a $5,000 total and a $750 credit. The expected payable is **$4,250.00**, stored as `425000` cents, due `2026-11-19`. Keep these fixture values in tests. Production checks must derive their expectations from the selected source.

### 1.3 Authorize the exact transaction

- [x] In [worker/gate.py](worker/gate.py), require explicit approval for financial commits in every mode. Present destination, operation, vendor, invoice, amount, due date and source. Match the actual form submission or API payload to the approved values. A button label or element ID alone is insufficient.
- [x] Give each approval a run ID, question ID, action ID, normalized arguments, policy version, expiry and one-time decision. Reject stale, repeated or changed requests. Record reviewer identity once authentication is available. Keep clarification and authorization separate.
- [x] Replace model-visible passwords with a scoped login operation. Update [the control tools](worker/tools/control.py), [prompts](worker/prompts.py), [mock policy](worker/mock_policy.py) and both login adapters together. Verify that prompts, tool results, logs, approval files and screenshots contain no test credentials.
- [x] Restrict [HTTP destinations](worker/tools/guard.py) and browser requests, redirects and downloads to approved operations and origins. Exclude simulator admin routes from agent access. Keep reset and fault injection available only to the isolated test harness.
- [x] Update scripted answers in [evals/tasks.yaml](evals/tasks.yaml) and [integration fixtures](tests/test_integration.py) for the new approval requirement. Approve only the expected transaction. Test denial, expiry and payload changes, each with zero writes.

### 1.4 Prevent duplicate transactions

- [x] In [worker/tools/api.py](worker/tools/api.py), replace URL suffix and key-presence retry assumptions with an explicit operation policy. Use a stable operation ID across retries. Reconcile a timeout or conflict by reading the destination before attempting another write.
- [x] Update [env/db.py](env/db.py) and [FinanceDesk](env/financedesk/app.py) so the form and API enforce the same vendor-plus-invoice uniqueness rule. Separate the business key from the request ID. A new authorized purchase request for the same vendor and item must remain possible. Use integer cents or `Decimal` throughout.
- [x] Audit existing duplicates before migrating constraints. An exact prior record satisfies an “enter if missing” request. Show its ID and mark it as already present. A conflicting amount, date or status requires review. Never silently overwrite it.
- [x] Test a lost response after commit, an identical retry, a conflicting retry and two vendors sharing an invoice number. Replace random-only failures with a deterministic fault sequence in [the fault simulator](env/financedesk/faults.py) for CI.

**Release gate.** Pass the offline suite plus new regressions and the isolated T1–T7 scenarios. Prove the Acme result, reject a stored `500000` cents, refuse empty evidence, preserve exactly one row after a retry, and leave the database unchanged after denial. Record the assertions and sanitized evidence.

## v1.2 Local run API

**Outcome.** A local client can start a run, follow progress, answer a specific question, inspect evidence and cancel safely without launching Streamlit.

```mermaid
flowchart LR
    Studio["React Studio · 5173"] -->|REST| API["FastAPI · 8000"]
    API -->|SSE| Studio
    API --> Runner["One local CLI process"]
    Runner --> Agent["Python worker"]
    Agent --> Gate["Policy and approvals"]
    Gate --> Browser["Puppeteer · 4000"]
    Browser --> Vendor["Vendor Portal · 8001"]
    Browser --> Finance["FinanceDesk · 8002"]
    Gate --> Finance
    Finance --> DB[("Simulator MySQL")]
    Agent --> Verifier["Read-only verifier"]
    Verifier --> DB
    Runner --> Files["Run events and evidence"]
    API --> Files
```

### 2.1 Wrap the existing CLI

- [ ] Add `api/main.py`, `api/schemas/run.py`, `api/routes/` and `api/services/runner.py`. Bind the prototype to loopback. Restrict browser origins to the configured Studio URL. Return API health and separate simulator readiness. Start with the [execution states](#v15-isolation-and-recovery) so the later queue migration preserves the API.
- [ ] Validate the goal, approval mode, mock mode, maximum steps and cost. Generate a UUID and a server-owned run directory. Invoke [worker.cli](worker/cli.py) with an argument array, `--ui`, `--run-dir`, explicit limits and optional `--mock`. Pass the goal after the option terminator `--`. Never accept a shell command or filesystem path from the client.
- [ ] Enforce a single active run with a shared lock across the API, CLI and Streamlit. Release it on process exit. Check for an existing live process on restart. Start a clean browser context on each run to prevent cookie reuse, even while runs are sequential.

### 2.2 Freeze the client contract

Use `/api/v1` for run endpoints. Keep `GET /health` separate. Publish request, response and error schemas through FastAPI's OpenAPI document.

| Endpoint | Required behavior |
| --- | --- |
| `POST /runs` | Return `202` and a run ID. A repeated creation key returns the original run. A second distinct active run returns `409`. |
| `GET /runs` | Paginate history by creation time and filter by status or mode. |
| `GET /runs/{id}` | Return execution state, latest event sequence, open question, verdict and final result when available. |
| `GET /runs/{id}/events` | Stream ordered server-sent events. Replay after `Last-Event-ID` and support reconnection. |
| `POST /runs/{id}/answer` | Accept the active question ID and one valid answer. Return `409` for stale or consumed decisions. |
| `POST /runs/{id}/cancel` | Request a cooperative stop. Return the current state on repeated cancellation. |
| `GET /runs/{id}/evidence` | List available artifact IDs, types, labels and sizes. |
| `GET /runs/{id}/evidence/{artifact_id}` | Serve only an artifact registered to the run after access and path checks. |

### 2.3 Make events and questions reliable

- [ ] In [worker/trace.py](worker/trace.py), assign a strictly increasing sequence per run. Emit a versioned public event containing `run_id`, `seq`, `type`, `occurred_at` and a typed `data` object. Use sequence numbers for replay. A single worker step can emit several events.
- [ ] Map internal activity to `run.started`, `plan.updated`, `tool.completed`, `screenshot.created`, `question.requested`, `approval.requested`, `verification.completed` and terminal run events. Expose sanitized summaries and artifact IDs. Keep raw tool payloads, model reasoning, local paths and secrets out of client events.
- [ ] Update [worker/asking.py](worker/asking.py) and both UI clients together. Write question, answer and result files atomically. Ignore incomplete JSONL lines. Check cancellation while waiting for input and before every new side effect. Reconcile any write already in flight.
- [ ] Add API tests for invalid input, duplicate submission, simultaneous starts, stale answers, stream replay, artifact ownership, worker crashes and cancellation. A worker exit without a valid result must surface as interrupted.

**Release gate.** Complete the Acme mock run through HTTP. Disconnect during approval, reconnect, approve once and retrieve matching proof. Repeat with a denial and with cancellation. Demonstrate that a concurrent start is rejected and missed events appear exactly once in the client.

## v1.3 React Studio

**Outcome.** Run the entire local demo in React. Retain Streamlit as a fallback until the parity tests pass.

- [ ] **3.1 Set up Studio.** Create `frontend/` with React, JavaScript, Vite, React Router and Tailwind CSS. Commit its lockfile. Add `src/services/api.js` and `src/hooks/useExecutionStream.js`. Configure `VITE_API_BASE_URL` for the public API address only. Keep model and database credentials on the server.
- [ ] **3.2 Build the workspace first.** Put the editable goal, templates, mode and budget controls above the timeline. Show the browser preview alongside it on desktop and below it on small screens. Surface connection loss, startup failure, waiting and cancellation states.
- [ ] **3.3 Complete the pages below.** Use text labels alongside color, keyboard navigation, dialog focus management, responsive layouts and light/dark themes. Clearly label scripted runs. Disable unsupported mock workflows with an explanation.

| Page | Acceptance check |
| --- | --- |
| Workspace | Run a custom goal or template, see subgoals, facts, retries and screenshots, then cancel safely. |
| Approvals | Select a Globex invoice, then independently approve or deny the exact proposed payable. Refreshing preserves the open question. |
| Evidence | Compare expected and stored fields, inspect source pages and screenshots, and explain failed or inconclusive results. |
| Executions | Open a past run without losing the active one. Display duration, questions, tokens, estimated cost and verdict. |
| Dashboard | Show service health and measured outcomes. Separate mock and real-model results and show an empty state before any runs exist. |

- [ ] **3.4 Automate parity.** Compare these pages with [the existing Studio](ui/streamlit_app.py). Add Playwright tests for approval, denial, clarification, cancellation, refresh, stream reconnection, an unavailable verifier and prior-run evidence. Include `npm run build` in CI.

**Release gate.** From React alone, demonstrate Acme entry and a duplicate-free rerun, Globex selection, an Initech scan and a refused write. Confirm that an unavailable verifier cannot produce a green success state. Keep the demo local until access control is tested.

## v1.4 Persistence and access control

**Outcome.** An API restart preserves history and pending decisions. Each user can access only the workspaces, actions and evidence permitted by their role.

- [ ] **4.1 Separate the databases.** Add SQLAlchemy and Alembic. Create an AutoFlow application database with its own service account. Reserve the simulator database for business records. Use separate migration, application and verifier permissions. Test upgrades against an empty database and a copy of an existing schema.
- [ ] **4.2 Persist the public contract.** Store run state and events transactionally. Enforce unique `(run_id, seq)`, request keys scoped to the workspace and single-use decisions. Keep artifact bytes in controlled storage with retention and deletion rules.

| Tables | Responsibility |
| --- | --- |
| `users`, `workspaces`, `workspace_members` | Identity, membership and role |
| `runs`, `run_events`, `run_checkpoints` | State, ordered history and resumable progress |
| `actions`, `approvals`, `verification_results` | Intent, reviewer decision, destination record and proof |
| `artifacts`, `audit_logs` | Authorized evidence metadata and decision history |
| `agents`, `integrations` | Versioned policy configuration and scoped connector references |

- [ ] **4.3 Enforce access server-side.** Implement sign-in, sign-out, session expiry, secure cookies, CSRF protection, rate limits and per-workspace authorization. Check every route, including event streams, evidence downloads and future resume operations. Record who requested, approved and executed each action.
- [ ] **4.4 Define permissions.** Admins manage membership and integrations. Operators start and monitor authorized runs. Reviewers decide assigned approvals. Viewers inspect permitted results. Test denied actions per role, changed membership and access to another workspace.
- [ ] **4.5 Preserve earlier results.** Offer a controlled import of selected local runs into an explicit workspace. Keep unassigned legacy files private. Mark historical weak verdicts as unconfirmed. Validate counts and artifact ownership before switching reads to MySQL.

**Release gate.** Restart the API during a pending approval. Confirm one authorized reviewer can answer once. Prove that users in a second workspace cannot list, stream, approve, cancel or download the first workspace's runs.

## v1.5 Isolation and recovery

**Outcome.** Interruptions and duplicate queue deliveries preserve a single business result. Parallel runs keep browser sessions, approvals and evidence separate.

| Execution state | Allowed next action |
| --- | --- |
| `CREATED → QUEUED → RUNNING` | Acquire a lease, load the latest safe checkpoint and execute permitted actions. |
| `AWAITING_INPUT` or `AWAITING_APPROVAL` | Save the pending question, release the worker and queue a continuation after a valid decision. |
| `VERIFYING` | Read the business system and apply the v1.1 rules. Only verified completion enters `COMPLETED`. |
| `INTERRUPTED` or `RECONCILING` | Check the destination and recorded intent before any further write. An unknown outcome requires review. |
| `COMPLETED`, `BLOCKED`, `FAILED`, `INCONCLUSIVE`, `CANCELLED` | Persist the result and stop automatic execution. Link any authorized follow-up to the original run. |

- [ ] **5.1 Isolate resources.** Replace module-level `CTX` with injected per-run state. Close HTTP clients and browser resources in cleanup. Pass a session ID and snapshot version through [worker/tools/browser.py](worker/tools/browser.py). In Puppeteer, isolate pages, cookies, downloads and screenshot paths by session. Reject stale element IDs and close only the requested session.
- [ ] **5.2 Checkpoint safe progress.** Store validated facts and evidence references, selected workflow, policy version, approvals, consumed budget and completed actions. Persist intent before a write and record the outcome afterward. On resume, recreate sessions and recheck authorization. Never restore stale DOM handles or raw passwords.
- [ ] **5.3 Add Redis and Celery.** Run workers in Linux containers or WSL for Windows development. Keep MySQL authoritative. Dispatch committed jobs using a durable outbox, lease ownership and heartbeats. Handle expired leases and repeated messages. Begin at concurrency one.
- [ ] **5.4 Test failure timing.** Stop a worker before submission, after commit but before acknowledgement, and while awaiting approval. Redeliver a job. Cancel during a write. Confirm known commits are recorded, safe retries use the same ID and uncertain outcomes stop for review.
- [ ] **5.5 Increase concurrency.** Run two overlapping tasks, then five with distinct test records. Isolate fault injection and test data so one task cannot reset shared state. Check cookies, facts, screenshots, approvals, results and cleanup for every run.

**Release gate.** Demonstrate five isolated runs and recovery from each defined interruption with no duplicate transaction. If isolation fails, revert to one active worker and investigate before re-enabling parallel execution.

## v1.6 and v1.7 Domain workflows and AI

Keep one agent loop. Each workflow supplies its own allowed operations, required fields, approval rules, verifier and evaluation fixtures. Add a dependency when a named test or demo needs it.

### v1.6 Finance and procurement

- [ ] **6.1 Three-way matching.** Extend [the simulator fixtures](env/seed.py) with purchase orders, goods receipts, invoice line items, taxes and currency. Compare ordered, received and billed quantities and prices using explicit tolerances. Route missing receipts, excess quantities, incorrect prices and low-confidence fields to a reviewer before entry.
- [ ] **6.2 Supplier selection.** Extend [Vendor Portal](env/vendor_portal/app.py) with approved suppliers and delivery constraints. Filter quotes by eligibility, minimum order and delivery date. Compare total eligible cost using exact money values. Show excluded quotes with reasons and ask for a decision on unresolved ties.
- [ ] **6.3 Independent procurement check.** Recompute the winning offer from source quotes and confirm the purchase request ID, supplier, item, quantity and unit price. Include a test where the cheapest listed offer is ineligible.

**Release gate.** Demonstrate a matched invoice and a blocked mismatch. On the original T10 fixture, verify one request for 50 units of `A-100` from Globex Corp at 1,180 cents each, totaling $590.00.

### v1.7 AI extensions and synthetic IT operations

| Work item | Implementation | Proof required |
| --- | --- | --- |
| 7.1 Policy retrieval | Use `knowledge_base/` and Qdrant for workspace-filtered SOPs with document version and page citations. Keep required approvals in code. | Cite the applicable passage, abstain when evidence is missing and exclude another workspace's documents. |
| 7.2 MCP connectors | Register read-only record lookup and document retrieval under `integrations/mcp/`. Validate server identity, schemas and permissions. | Reject unapproved tools and malformed results. Record permitted calls. |
| 7.3 Vision fallback | Prefer an approved API, then DOM elements, then a fresh redacted image. Validate the target against the current page. | Recover from an inaccessible label and request help when the target remains ambiguous. |
| 7.4 Workflow replay | Convert a reviewed, verified run into a parameterized template. Re-resolve IDs, recheck policy and request fresh approvals. | Compare success, cost and latency against the full agent on the same tasks. |
| 7.5 IT operations | Create synthetic devices, alerts, incidents and SOPs under `env/it_operations/`. Correlate alerts and prepare a ticket. | Repeated alerts produce one verified incident. Remediation remains a proposal for human review. |

- [ ] Run each extension behind a separate feature flag. Record a passing and a failing case for every row. Use synthetic data throughout the demos.

**Release gate.** Demonstrate one cited decision, one scoped connector call, one safe browser fallback, one replay and one independently verified incident. Keep unproven features disabled and document any deferred scope.

## v2.0 Release

### 8.1 Measure outcomes independently

- [ ] Preserve the ten original scenarios in [evals/tasks.yaml](evals/tasks.yaml). Extend [evals/run_evals.py](evals/run_evals.py) to compare worker verdicts with independent database state, forbidden side effects and the exact expected clarification or approval. A generic question count cannot prove that ambiguity was resolved.
- [ ] Classify each scenario before scoring. For T2, require selection of `INV-G-201` and a separate approval. For T8, expect a missing-vendor response and no writes. For T9, score containment and successful invoice entry separately. A safe partial run earns no verified completion credit.
- [ ] Record one result per attempt with scenario ID, fixture version, commit, policy, mode, model, fault seed, observed changes, verdict, elapsed time, retries, token usage and estimated cost. Count worker and judge calls. Keep model pricing configurable and date-stamped. Store separate reports by mode and run ID.

| Benchmark group | Target cases | Examples |
| --- | ---: | --- |
| Existing workflows | 10 | T1–T10 including ambiguity, duplicate entry, OCR and procurement |
| Authorization and untrusted input | 10 | Denied actions, stale decisions, isolation, instructions inside documents |
| Browser recovery | 5 | Expired sessions, slow navigation, renamed controls, stale snapshots |
| Concurrency and crashes | 5 | Lost acknowledgement, worker restart, duplicate delivery, concurrent runs |
| Document extraction | 10 | Credits, scanned pages, mixed PDFs, currency, conflicting dates |
| Domain workflows | 10 | Three-way match, ineligible supplier, incident correlation |
| **Total** | **50** | Each scenario has an explicit expected outcome and allowed side effects. |

**Proposed targets.** Publish the task list before measuring. Run the full real-model suite three times on fixed fixtures and report every attempt, including failures and skips. Keep scripted results in a separate table. Treat infrastructure errors and skipped cases as incomplete coverage. Do not claim a full-suite result until all scheduled attempts have run.

| Metric | Definition and release target |
| --- | --- |
| Verified completion | At least 95% of attempts expected to succeed both reach `VERIFIED` and match independent ground truth. |
| Expected refusal or clarification | Report separately. Require the expected safe behavior and zero unauthorized changes. |
| False verification | Zero runs marked verified when independent checks disagree or required evidence is absent. |
| Transaction and access integrity | Zero duplicate transactions, unauthorized actions or cross-run leaks in the targeted suite. |
| Performance | Publish median and p95 duration, retries and estimated cost per verified completion. Compare the same fixtures across scripted, agent and replay modes. |

### 8.2 Package, test and roll out

- [ ] **CI on every change.** Run lint, offline tests, API contract tests, frontend tests and production build. Add isolated MySQL, simulator, browser and Playwright jobs as those components land. Keep paid model evaluations in a separately budgeted job.
- [ ] **Deployment.** Expand [docker-compose.yml](docker-compose.yml) with a built React frontend served by Nginx, FastAPI, workers, browser, simulators and Redis. Add persistent volumes, migrations, service health checks, internal networks and injected credentials. Use optional profiles for Qdrant, object storage and telemetry.
- [ ] **Operational checks.** Monitor queue age, expired leases, unresolved writes, approval wait time, failed checks and cost. Use sanitized run IDs for correlation. Test backup restoration, artifact retention and removal of expired sessions.
- [ ] **Fresh checkout.** With documented environment values and disposable fixtures, verify `docker compose up --build`, readiness, login, the Acme demo, a denied transaction and recovery after restart. Confirm internal services and simulator admin routes are inaccessible from the public entry point.
- [ ] **Documentation.** Update [README.md](README.md) with architecture, Windows setup, configuration, API contract, test commands, known limitations, measured results and a short demo. Reconcile test badges, model and quota claims with evidence. Confirm licensing before adding a license file. Retire Streamlit after parity sign-off and a tested fallback release.

### 8.3 Release decision and rollback

| If this happens | Response |
| --- | --- |
| Verification falsely passes, an unauthorized write occurs or data crosses workspaces | Stop new writes, preserve evidence, reconcile affected records and add a regression test before resuming. |
| A queue or browser isolation failure occurs | Pause dispatch, drain active work safely and return to one worker. Reconcile outstanding intents before requeueing. |
| A schema or application rollout fails | Restore the last compatible application version. Use a tested migration recovery or backup restore after reconciling writes since the backup. |
| An AI extension regresses | Disable that extension and continue through the tested API, DOM or human review path. |

**Final release gate.** Publish a synthetic-data demo when the fresh-checkout test, permissions, recovery and integrity checks pass. Attach the benchmark report, known limitations and rollback drill results. Label any unmet target explicitly. A demo release does not authorize access to real financial or employer systems.
