# Shop Voice

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

A governed voice agent for small production shops. An operator asks about a rush order by voice or text. The agent checks whether the order fits the shop's schedule, proposes a plan, and applies only the exact plan a human approved, exactly once.

**Status:** built Sep 10–22, 2026 during the Amazon Developer Hackathon window ("Build, Ship, Shape"); **not submitted** and unrelated to any other "ShopVoice" project in that event. It is a simulated Alexa+ experience (browser speech), not a deployed Alexa Skill. It is a prototype and uses synthetic shop data only.

## Architecture

- **Voice/text intake → bounded grammar.** Browser speech or typed text is interpreted against a narrow caps/polos order grammar. A deterministic offline interpreter is the default, and Amazon Bedrock is optional. A strict adapter refuses model output that does not fit the grammar instead of guessing.
- **8-tool Strands agent → exact-plan human approval.** A [Strands](https://strandsagents.com) agent with eight shop tools (intake, orders, inventory, capacity, blockers, scheduling, communications, apply) proposes a plan and pauses on a human interrupt. Approval is bound to the displayed proposal's SHA-256 hash and session, rechecked against current state, and committed atomically in SQLite.
- **Supervised execution limits, restart-safe receipts.** Each HTTP operation runs in a supervised worker with tool, iteration and time limits plus an explicit Stop. Committed decisions leave receipts that survive server restarts and can be read back without replaying the decision.

## Quick start (offline, no AWS account needed)

Requires Linux, Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --locked
uv run python -m shop_voice.web --runtime-dir "$HOME/.local/state/shop-voice/demo"
# open http://127.0.0.1:8765
```

Type `Create an order for 12 polos by Tuesday`, inspect the proposed schedule changes, then select **Approve** or **Reject**. More prompts are listed under [Offline demo details](#offline-demo-details).

Tests: `uv run pytest` runs **483 offline tests**. CI runs them on every push and pull request; they make no Bedrock calls.

## Live model finding: Amazon Nova Lite

- **3 of 12 correct.** In 12 live Nova Lite interpretation trials (4 supported utterances × 3 repeats), 3 produced the correct extraction, all of them for the polos inquiry. Every caps utterance failed. In six trials the model labelled a supported request `unsupported` with no fields, and three returned Markdown-fenced output that the strict parser rejected ([trial record](evidence/live-interpretation-reliability-2026-09-22.json)).
- **The boundary held.** Every failure ended as a refusal, never as a wrong order. No fields were invented and nothing fell back silently to offline mode. These trials exercised the interpretation adapter only, not the tool loop. A separate [live Stop-and-retry trial](evidence/live-stop-2026-09-22.json) passed.
- **What it implies:** with this model and prompt, live voice intake is not reliable enough to use. The guardrails turn model errors into refusals, not wrong orders, but refusing a valid request is still a functional failure. Three trials per utterance is a small sample, not a statistical estimate. The next steps would be a stronger model or constrained output and a larger eval set.

Not claimed: microphone or noisy-shop reliability, authentication, multi-tenancy or production operations. This is a trusted, local, single-operator prototype.

## Configured provider integration (offline verified; live evidence pending)

Provider construction and model-stream exceptions are sanitized at a typed SDK
boundary. Precommit failures return retryable HTTP 500, not durable 409 refusal;
resend the exact payload with a fresh execution capability. Genuine stale,
replay and binding conflicts remain refusals. After a decision commits, its
exact SQLite receipt remains authoritative and narration warnings are generic.
Initial binding checks all persisted conversation modes and all session bindings
(including terminal sessions) before writing `provider.json`; incompatible or
malformed provenance is rejected without migration or relabelling.
These are offline HTTP/subprocess SDK-double proofs, not live Bedrock evidence.

The public launcher now binds operator settings in private `provider.json` before
starting workers. Default is offline; an explicitly configured Bedrock runtime
uses the model adapter for interpretation and the same provider for preparation
and decision resume. HTTP bodies cannot select configuration. Restarting with
conflicting settings fails; missing or malformed worker bindings never fall back.
An omitted profile uses the normal AWS credential chain.

```bash
# Only after AWS access is configured and live execution is intended:
uv run python -m shop_voice.web --runtime-dir "$HOME/.local/state/shop-voice/bedrock" \
  --provider bedrock --model-id amazon.nova-lite-v1:0 --aws-region us-east-1
```

The visible label **Live Bedrock interpretation (configured)** identifies the
selected mode, not proof of a successful model invocation. Draft mode and
checkpoint provenance match that configuration. Current integration evidence uses
SDK doubles in real supervised HTTP workers—not live Bedrock. It verifies actual
request fields, clarification, correction, read-only inquiry, cancellation,
exact historical retry without another interpretation, approval with trusted
configuration, and sanitized model failure without offline fallback. Provider
failures return a retryable server error, not a durable message refusal. Model
interpretation stays outside SQLite transactions; receipt lookup precedes it and
full-state CAS is checked again before commit. The bounded supported grammar
still constrains accepted fields and intent; this is not general natural-language
understanding. Independent integration spec and quality reviews passed; fresh live evidence remains open.

## Offline demo details

```bash
uv sync --locked
uv run python -m shop_voice.web --runtime-dir "$HOME/.local/state/shop-voice/demo"
# open http://127.0.0.1:8765
```

Try `Can we fit 12 polos by Tuesday?` for a read-only feasibility preview, or `Create an order for 12 polos by Tuesday` for a reviewable draft. `Create an order for caps` asks for missing details; follow with `20 by Friday`. Before approval, `Actually make that 12 polos by Tuesday` corrects the same draft and invalidates the previous session; `cancel` disarms it. Unsupported/ambiguous text asks for clarification rather than inventing an order. Dates resolve against the fixed **September 7–11, 2026** synthetic calendar, never today's date. Only caps/polos, positive integer quantities and supported weekday/ISO deadlines are modeled.

The launcher requires an explicit persistent directory (`--runtime-dir`, or `SHOP_VOICE_RUNTIME_DIR`) and prints its path. Restart with the same command to retain conversations, reviews and results. Reset is explicit and non-destructive: select a new empty runtime directory; the launcher never clears an existing shop. It binds only to `127.0.0.1`; `SHOP_VOICE_PORT` defaults to 8765 (0 requests an ephemeral port, which is printed). No real purchasing or message sending occurs. New conversations get distinct request IDs; repeating the separate CLI fixture still refuses duplicate fixture intake.

### Explicit Stop

The browser reserves an exact start/decision payload with `POST /api/operations`
(`path`, `payload`) and sends its server-issued `operation_id` in `X-Shop-Operation`.
`POST /api/stop` accepts only that capability, waits for terminate/kill/reap, and
returns the same capability plus `stopped` or `completed` and the first handler
response. Committed decisions are never undone. The UI validates the capability
and completed decision session/hash/decision before accepting confirmation, even
when the original response arrives first. Unknown outcomes retain the exact
message retry payload; retry uses a fresh capability. Stop is not domain `cancel`.

Unused, inactive reservations expire after 60 seconds of server monotonic time;
expiry is enforced under the registry lock at reserve, launch and Stop lookups.
Expired tokens refuse with 409 and cannot target fresh operations. Capacity is
256 outstanding entries; active work is never expired solely because of age.
Capabilities are server-local, single-use and not authentication. This is a
trusted-local-files prototype, not a hostile multi-tenant security boundary.
Direct SDK/operator CLI execution remains cooperative-only.

Optional real Chromium Stop proof (existing host Playwright and Chromium required):

```bash
python3 tests/frontend_stop_browser.py --server-python "$PWD/.venv/bin/python3" \
  --output /tmp/shop-voice-stop-proof-unique
```

Three real-server scenarios passed: reaped worker plus original-response-first
Stop and exact retry, postcommit truthful completion, and New-view isolation.
The harness labels its SIGTERM-ignoring worker delay and delayed Stop delivery;
it does not fabricate successful backend responses. It writes fresh JSON and
screenshots and tears down the ephemeral server. This is separate from the six
existing browser recovery scenarios and does not establish microphone/cloud QA.

### Conversation HTTP contract

- `POST /api/start`: JSON object with nonempty `text`; optional paired `client_id` + `operation_id`; and, for a follow-up, paired `conversation_id` + integer `revision` from the last response. No provider/AWS fields are accepted. Omitted client/operation IDs are generated server-side, so callers needing safe retry **must supply and retain both**.
- A retry must resend the **identical entire payload** and client/operation IDs, including its original revision. Reusing an operation with different data or sending a new operation against a stale revision returns 409. A new operation without a conversation ID creates a distinct conversation; it never recovers an unrelated fixture.
- Responses include `conversation_id`, full snapshot `revision`, `draft_revision`, nested `conversation` (draft/status/issues), nullable `preview`, `session_id`, `preparation_id` and `proposal`, plus explicit configured-provider interpretation/intake labels. `revision` is the full conversation CAS token, not the draft revision. A feasible create automatically prepares a proposal; an inquiry does not.
- `GET /api/conversation?conversation_id=...` restores the current snapshot and reconciles any committed decision mirror. This read does not restart interrupted preparation; resend its original `POST /api/start` payload for that.
- Shape/type errors return 400; domain/stale/operation conflicts return 409; unexpected preparation failures return 500. Failed attempts may retain draft intake; no matching live proposal association means the store refuses execution.

The browser stores conversation and pending-operation identity locally. Historical operation receipts are labelled separately and never authorize review: the UI reconciles a current GET snapshot, rejects revision regressions, and guards asynchronous restores against newer interactions. Unknown outcomes retain the exact retry payload; definitive conflicts allow explicit discard after reconciliation, preserving the conversation for correction. The visible current draft shows product, quantity and deadline from the same snapshot as the approval identity. Executable JS regressions and six real-Chromium scenarios cover lost responses followed by correction/cancellation/approval/rejection, conflict recovery, and delayed restore after a new interaction.

## Approval boundary and local threat model

`POST /api/decide` requires exactly `decision`, `session_id`, and `proposal_hash`. The server forwards this reviewed identity to `resume_cli`; it never accepts provider/model/AWS configuration from the HTTP body. For a retained offline runtime, the equivalent operator command is:

```bash
uv run python -m shop_voice.resume_cli /path/to/runtime approve \
  --session-id REVIEWED_SESSION_ID --proposal-hash FULL_REVIEWED_SHA256
```

For an explicitly authorized Bedrock CLI run, resume must additionally use the same operator-owned `--provider`, `--model-id`, `--aws-profile`, and `--aws-region` as start. `bedrock_evidence` now forwards these values and the reviewed identity; its reporting compares the final revision to the persisted proposal's base revision. This wiring was tested offline, not against current Bedrock.

Each checkpoint lives at `checkpoints/<session_id>.json`. An independent SQLite session registration binds it to the shop, target order, canonical proposal, state digest, provider configuration, agent and pending SDK interrupt digest. Resume verifies the restored pending interrupt before deciding. Under `BEGIN IMMEDIATE`, SQLite rechecks registration, terminal status, canonical proposal integrity and current revision/digest, then commits decision, domain application (approval only), audit and terminal status together. Rejection is terminal and retains intake; new intake advances the revision and invalidates older reviews. In-process resume is supported; different process IDs are evidence, not authorization.

**The SQLite transaction does not include Strands or checkpoint files.** Application commits *before* the SDK receives `interruptResponse`. The session-bound domain receipt is reconstructable from SQLite terminal status and the atomic decision audit, including its `commit_revision`. SDK exceptions now return the truthful applied/rejected result with a separate `narration_warning`, not `RESUME_REFUSED`/HTTP 409. The browser uses the returned status and exposes that warning. Duplicate and opposite decisions still refuse the terminal session without another decision, mutation or audit event; read the original result instead.

If a response is lost or the process dies, retrieve the exact committed receipt without replaying the decision:

```bash
uv run python -m shop_voice.resume_cli /path/to/runtime result \
  --session-id REVIEWED_SESSION_ID --proposal-hash FULL_REVIEWED_SHA256
# Read-only HTTP equivalent (same full reviewed identity):
curl 'http://127.0.0.1:8765/api/result?session_id=REVIEWED_SESSION_ID&proposal_hash=FULL_REVIEWED_SHA256'
```

Result reads require the exact session/hash and work after later intake, server restarts, or loss of SDK/checkpoint files. They report the original domain outcome and commit revision, not current shop freshness or SDK narration completion. No model/provider call is needed. Keep the reviewed identity; this is not a public list of all receipts.

SQLite registration is authoritative checkpoint metadata. Publication writes a flushed temporary file then uses `os.replace`, with a persisted publication marker. For a **conversation**, resend the exact original `POST /api/start` payload (same client/operation IDs) after a crash between registration and association. The reservation finds the original order/session/hash, associates the live draft, verifies the saved pending SDK interrupt and canonical/config/freshness checks, then publishes without another intake. A real HTTP server process is killed at this boundary in the test suite. Unassociated sessions cannot execute.

For the **separate operator fixture**, use `run_workflow` with its original session ID to recover interrupted publication; a new HTTP request must not hijack it:

```bash
uv run python -c 'from pathlib import Path; from shop_voice.workflow import run_workflow; print(run_workflow(Path("/path/to/runtime"), session_id="ORIGINAL_SESSION_ID"))'
```

Publication errors include the session/hash. An existing malformed or mismatching published file is refused, never silently overwritten. For a partial **unpublished fixture** file only, explicitly recover using the operator-owned Python entry point:

```bash
uv run python -c 'from pathlib import Path; from shop_voice.workflow import run_workflow; print(run_workflow(Path("/path/to/runtime"), session_id="ORIGINAL_SESSION_ID", recover_checkpoint=True))'
```

Valid JSON that disagrees with the registered binding remains refused even with this flag. These tests cover process interruption, atomic publication failure and recovery, not power loss or a distributed DB+SDK transaction. Conversation tests also cover retry after a raised agent-construction failure; arbitrary process death before registration (for example mid-tool/model execution) is not established by that test. SDK narration is not automatically replayed. Recover pending work before introducing unrelated intake: canonical freshness checks deliberately refuse stale reviews.

This is a **trusted local-files, single-operator demo**, not authentication or multi-tenancy. Hashes detect mismatches; they are not signatures, credentials, or proof that a human reviewed every field. Anyone able to edit the DB and runtime files or execute trusted server code is outside the protection boundary. Keep those files/configuration private and the HTTP server on loopback; loopback alone is not an authorization system. The cooperative runtime-wide lock uses POSIX `fcntl.flock`, tested on Linux, and is not Windows-portable. It protects SDK files only among cooperating processes, while SQLite independently serializes decisions. No production auth, malicious-local-writer resistance, or distributed filesystem guarantees are claimed.

## Tests

```bash
# Existing spike/evidence checks (offline)
uv run python -m pytest tests/test_spike.py tests/test_evidence.py -v

# Domain repair checks (offline, passing)
uv run python -m pytest tests/test_planning_contract.py tests/test_schedule_validation.py -v

# Approval/session safety and offline evidence-CLI compatibility
uv run python -m pytest tests/test_approval_contract.py tests/test_restart_recovery.py tests/test_recovery_boundaries.py tests/test_evidence_cli.py -v

# Request interpretation, HTTP, retry and preparation integration (offline)
uv run python -m pytest tests/test_web_contract.py tests/test_conversation_http.py tests/test_conversation_workflow.py -v

# Full suite: 483 tests
uv run python -m pytest -q -o addopts='' --tb=short
uv run ruff check .
uv run ruff format --check .
```

The HTTP/domain contract tests use real ephemeral loopback servers and isolated SQLite stores. Approval tests also inject state races and SDK failures. Restart checks launch three separate real `shop_voice.web` processes on ephemeral loopback ports with the same persistent runtime (flag and environment forms); each process is stopped in `finally`. Separate fresh interpreters exit immediately after domain commit or session registration to verify public result recovery, explicit fixture recovery, and exact-payload conversation start retry without duplicate intake. A separate check proves a new HTTP conversation does not recover an unrelated unpublished fixture. JSON shape/type tests require 400 with no canonical writes, including list/dict decision values that formerly disconnected the socket. Evidence-CLI tests intercept cloud boundaries to check argument passing, or substitute deterministic provider constants and execute the actual CLI subprocess; temporary reports identify that offline provider. None calls Bedrock or hides defects with `xfail`. Historical evidence files remain unchanged. These checks do not substitute for browser QA.

## Development log

Acceptance history recorded during the Sep 10–22 build. It is kept for transparency; the sections above describe the current state.

### September 22 acceptance update

**The live-model reliability gate failed.** In [12 real Nova Lite interpretation trials](evidence/live-interpretation-reliability-2026-09-22.json), three produced the expected extraction, six refused or disagreed, and three returned fenced output. These are three trials per utterance, not a statistical reliability estimate. The strict adapter protected the boundary, but a safe refusal is still a functional failure for these supported inputs. Nova Pro attempts were denied; no model switch or fallback was made.

A separate [live Stop-and-retry trial](evidence/live-stop-2026-09-22.json) passed against isolated `eddaa9f`: the local worker was reaped before confirmation and exact retry reached review. This does not prove remote cancellation/billing cessation or live postcommit cancellation. Microphone/noisy-shop acceptance remains open. Independent specification and quality reviews approved the new evidence records, CI configuration and submission drafts. The refusal-guidance repair also passed independent specification and quality review: known intent now receives an honest full-request restatement message without accepting any refused fields. This changes guidance, not model reliability.

The [offline walkthrough](docs/archive/submission/JUDGING.md) was checked in real Chromium after a clean locked install, except for its server-restart beat. Restart recovery has separate automated-test coverage; the exact documented restart sequence was not exercised in this browser run. [Submission drafts](docs/archive/submission/READINESS.md) were prepared but never submitted.

### Earlier September 11 checkpoint

> **Earlier bounded live checkpoint:** [Bounded Bedrock browser/HTTP observations](evidence/live-http-2026-09-11.json) now cover a read-only polos inquiry, create/correction, reject, exact-plan approval, duplicate refusal, restart receipt recovery, and a polos infeasibility refusal. The initial prompt failed on Markdown-fenced JSON; a prompt-only adjustment succeeded without relaxing parsing. Caps clarification quality, reliability across repeated runs, microphone/noisy-shop performance, and live in-flight Stop remain open. Independent spec and quality reviews approved this narrow prompt/evidence change; the full offline suite passed at that checkpoint. This is not full product acceptance. Earlier provider-integration descriptions below retain their offline evidence scope.

**Provider-integration checkpoint: offline verification and independent spec/quality review passed; live product/release gates remained open.** See [SPIKE_VERDICT.md](SPIKE_VERDICT.md) for current evidence scope and the separate historical spike record.

- A feasible create request reserves a labelled **draft intake**, not an accepted job, before approval. Inquiries and incomplete requests can persist conversation metadata but do not write canonical orders, proposals, schedule, procurement or domain audit. Rejecting or cancelling after intake retains that draft; rejection leaves schedule and procurement/inventory unchanged **from the interrupted state**.
- The browser now sends the displayed proposal's full hash and session identity. Offline checks exercise exact review binding, SQLite decision races, terminal rejection, stale-state refusal, in-process/fresh-process resume, and server reconstruction with the same runtime directory. Browser rendering and live-provider behavior are not established by these tests.
- At that checkpoint the full offline suite passed, including bounded planning/validation, exact approval binding, conversations, distinct HTTP inputs, corrections/cancellation, concurrent preparation/decision boundaries and real-process restart recovery. No failures are hidden with `xfail`. Renewed independent spec and quality reviews passed. After the worker-result transport repair, separate real-Chromium runs passed six recovery scenarios with no page errors and three Stop scenarios; microphone and live-provider validation remain separate.
- The corrected synthetic fixture and revision-advancing intake change current proposal hashes. Historical Bedrock reports below were not regenerated and do not validate the repaired planner or approval boundary.
- Stored [Bedrock approval](evidence/bedrock-approval.json) and [rejection](evidence/bedrock-rejection.json) reports cover separate fixed-scenario CLI runs. They are **not live Bedrock UI evidence**, nor proof of schedule feasibility. The default web route remains offline; configured Bedrock uses the new adapter and requires separate live validation.
- Speech recognition/synthesis are browser-dependent simulation features. The noise toggle changes guidance only; hold-to-talk and real-shop acoustic reliability are not verified.
- **Execution limits:** the SDK enforces operator-owned limits of 16 tool attempts, 16 model iterations, three invalid calls and a 60-second cooperative deadline per invocation. HTTP preparation/decision workers additionally have a 60-second supervised deadline: terminate, kill if necessary, and reap before responding. Committed decisions remain authoritative after timeout or abnormal exit, including exit code 1 without an explicit refusal. Direct SDK/operator CLIs remain cooperative-only. Explicit browser Stop is connected to an operation-bound supervisor capability. New conversation and disconnect only detach the view; neither implicitly cancels execution. Live integration and microphone QA remain outstanding.

SDK and tooling observations are kept in the [friction log](FRICTION_LOG.md).

## How It Was Built

Shop Voice was designed, specified, and reviewed by James Sesler, who also owns its testing and releases. AI coding agents wrote much of the implementation. [`SPIKE_VERDICT.md`](SPIKE_VERDICT.md) and the [Development log](#development-log) record the acceptance checkpoints of the Sep 10–22 build, including the independent specification and quality reviews noted there and the live-model gate that failed. The measured live trials are kept in [`evidence/`](evidence/), and SDK and tooling friction in [`FRICTION_LOG.md`](FRICTION_LOG.md). CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs Ruff lint, a Ruff format check, the offline test suite and a whitespace check on pull requests and pushes to `main`.

## Prior-work disclosure

Shop Voice was written from scratch during the hackathon window. The domain (small embroidery/decorated-apparel production shops) and the governance pattern (hash-bound approval, restart-safe resume) are informed by the author's earlier [Production Orchestrator](https://github.com/TheAmericanMaker/production-orchestrator) work; no code, prompts, UI, assets, schema, data, or fixtures are reused.

## License

Apache-2.0.