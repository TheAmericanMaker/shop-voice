# Spike Verdict — Shop Voice

> **Historical engineering record** from the Sep 10–22, 2026 build ("Task N" labels are internal build steps). Test counts are as of each checkpoint; the current suite has 483 tests. See [README.md](README.md) for current status.

> Historical spike: September 10, 2026
> Scope correction: Task 1 at baseline `efc5f8c`
> Contest: Build, Ship, Shape: Amazon Developer Hackathon (Alexa+ simulated track + AWS Builder mini challenge)

## September 22 acceptance update

The repeated live interpretation evaluation failed its functional gate: **3/12 correct extractions**, six safe refusals/disagreements, and three formatting refusals. See [the measured trials](evidence/live-interpretation-reliability-2026-09-22.json). This supersedes any inference of reliability from the earlier bounded success below. Nova Pro access was denied; no default model was changed. A separate [real Bedrock Stop/retry trial](evidence/live-stop-2026-09-22.json) passed; limitations are recorded there. Independent specification and quality reviews approved the new evidence records.

## Earlier September 11 live checkpoint

> **Earlier bounded live checkpoint:** [Bounded Bedrock browser/HTTP observations](evidence/live-http-2026-09-11.json) now cover a read-only polos inquiry, create/correction, reject, exact-plan approval, duplicate refusal, restart receipt recovery, and a polos infeasibility refusal. The initial prompt failed on Markdown-fenced JSON; a prompt-only adjustment succeeded without relaxing parsing. Caps clarification quality, reliability across repeated runs, microphone/noisy-shop performance, and live in-flight Stop remain open. Independent spec and quality reviews approved this narrow prompt/evidence change; the full offline suite passes 472 tests. This is not full product acceptance. Earlier Task5b-only descriptions below retain their offline evidence scope.

## Reviewed Task5b checkpoint — offline provider integration

Historical Task5b verification: **471 offline tests passed**. Failing-first regressions
reproduced provider diagnostic leaks, mistaken HTTP 409 classification and unsafe
initial binding of legacy offline conversations/terminal sessions. The repaired
SDK-only boundary returns sanitized retryable failures, preserves genuine domain
refusals and exact postcommit receipts, and leaves compatible legacy provenance
unchanged. HTTP tests use supervised fresh processes with SDK doubles, including
factory/profile and ValueError/RuntimeError streaming failures for approve/reject.
Trusted worker-result transport, budget, Stop and replay regressions remain green.
Renewed independent spec and quality reviews passed. No live-cloud evidence is claimed.

Task 5b now connects trusted runtime configuration through the public launcher, supervised interpretation/preparation and decision resume. SDK doubles exercised the same HTTP paths; no new cloud calls were made. Normal AWS-chain configuration, restart mismatch refusal, provenance, input-dependent drafts, retry call counts and model-failure non-fallback checks pass. Parent independently ran all 471 tests and reran six Chromium recovery cases and three Chromium Stop cases after the worker-result transport repair. Renewed independent spec and quality reviews approved this integration within the trusted-local, single-operator scope.

At the Task5b checkpoint, the full offline suite passed **471 tests**, with Ruff check/format and `git diff --check` passing. The former HTTP-input failures are resolved by request-driven integration, not by returning the fixture for every request. This is still a limited **OFFLINE deterministic interpretation** prototype: caps/polos, explicit integer quantities, and the synthetic September 7–11, 2026 calendar. Renewed independent spec and quality reviews passed. Six real-Chromium recovery scenarios passed with no page errors, alongside three Stop scenarios, after the provider/worker repairs. Live-provider and microphone validation remain separate gates. No new live Bedrock runs were performed; historical cloud reports are unchanged.

The repaired planner allocates complete work into compatible free capacity on/before the deadline or refuses infeasible requests. Explicit whole-booking moves remove their source and conserve work. Procurement creates pending tasks rather than received stock; allocations remain conditional on materials. Operator drafts follow the actual allocation. The synthetic JERSEY fixture is now consistent (30 polos, six hours), changing the current proposal hash; historical cloud reports are not current validation.

```bash
uv run python -m pytest -q -o addopts='' --tb=short
# Task5b historical result: 471 passed
uv run ruff check .
uv run ruff format --check .
git diff --check
```

Task 3 binds explicit client-reviewed session/hash to a registered checkpoint, canonical pending SDK state and trusted server configuration. SQLite repeats freshness and terminal checks under `BEGIN IMMEDIATE`; approval commits domain application with the decision, while rejection is terminal and retains intake. Intake now advances revision: the current fixed scenario ends at revision 3 on approval or 2 on rejection, not the historical cloud reports' 2/1. The evidence CLI forwards the new required identity/config arguments and derives expected revisions from the canonical proposal. Both compatibility defects had failing offline tests before repair.

The domain decision still commits before SDK `interruptResponse`, but SDK exceptions now return the committed outcome plus a separate narration warning. Read-only CLI `result` and HTTP `/api/result` recover the session/hash receipt and original commit revision after process death, later intake and missing SDK files. Retries/opposite decisions refuse without duplicate audits. Checkpoints publish through temporary-file replacement; registered metadata plus verified saved pending SDK state recover interrupted publication without reintake. Published malformed/tampered files remain refused. Tests include real process exits after commit/registration, not power-loss durability; DB and SDK are not a distributed transaction. Arbitrary pre-registration process death remains outside the demonstrated recovery gate, distinct from tested retry after a raised agent-construction error. See the [approval boundary and local threat model](README.md#approval-boundary-and-local-threat-model): local files/server code are trusted, hashes are not authentication, and the cooperative `fcntl` lock is Linux-tested rather than Windows-portable.

Task 4c connects validated conversations to real SDK preparation: inquiries are read-only to canonical shop state, incomplete/ambiguous input asks for clarification, creates reserve draft intake, corrections replan the same request and disarm old sessions, and cancellation never accepts a job. SQLite reserves intake under full conversation revision CAS; SDK execution happens outside the SQLite transaction while the cooperative runtime lock serializes preparation. Unassociated registrations cannot execute. Approval is still the only step that accepts/applies the reviewed job, and rejected/cancelled draft intake is retained.

**Finisher RED → GREEN:** the inherited integration run reproduced a weekday-string oracle failure and a fixture-recovery test incorrectly calling the new conversation route. The HTTP test now compares the exact product/quantity plus unique calendar-day meaning (ISO dates are not weakened to arbitrary strings). Fixture process-death coverage uses the supported explicit `run_workflow(..., session_id=...)` operator recovery path. Added a real serving-process exit immediately after SQLite registration, then restarted the public HTTP launcher and retried the exact client/operation payload: original request/order/session/hash retained, one intake and no duplicate conversation/session. A separate test verifies a new request does not hijack an unpublished fixture. Existing crash/disarmed-session, tamper, races and stale-decision checks remain. New invalid-decision list/dict tests first reproduced socket disconnects; type validation now returns 400 without canonical writes. Non-object JSON also returns 400 after the lint-required TypeError refactor.

The [conversation API](README.md#conversation-http-contract) exposes payload-bound `POST /api/start` retry and `GET /api/conversation` restore, alongside unchanged exact-identity `/api/decide` and `/api/result`. The real web launcher requires `--runtime-dir` or `SHOP_VOICE_RUNTIME_DIR`, retains it across launches, and binds loopback. A three-process ephemeral-port test starts a review, restarts to approve once, then restarts again to read its committed result. Reset means explicitly selecting a new directory, never clearing the old one.

**Task 4d execution bounds:** actual SDK hooks now enforce 16 tool attempts, 16 model iterations, three invalid calls and a 60-second cooperative deadline per invocation; sequential tools and disabled SDK retries prevent sibling work/retries from escaping those limits. HTTP preparation and decision workers additionally run under a 60-second supervisor deadline with terminate/kill/reap before returning. Real-process tests cover no late writes, lock release, exact retry and postcommit receipt recovery, including abnormal exit code 1. Direct SDK/operator CLIs remain cooperative-only; explicit browser Stop is now wired through a server-issued exact-payload capability, with a 60-second monotonic TTL for unused inactive reservations and no age-based expiry of active workers. New/disconnect do not implicitly cancel. Independent backend-budget and Stop follow-up spec and quality reviews passed; live-provider enablement remains a separate gate. Historical-receipt reconciliation, guarded asynchronous restore, explicit refused-operation discard, and the visible current-draft summary are now covered by executable interaction regressions and a real-Chromium run. The parent observed the missing-summary browser assertion fail before repair, then pass with visible corrected quantity/product/deadline. The Stop follow-up reproduced expiry, original-first feedback and mismatched-confirmation failures before repair; 435 offline tests now pass. Three optional real-Chromium Stop scenarios exercise real worker reaping, original-first response ordering, exact retry, postcommit truth and New isolation, using explicitly controlled worker delays and actual backend responses. Runtime files remain trusted local inputs; capabilities are not authentication. Still outstanding: live-provider UI evidence, microphone interaction, shop trial and submission assets. No new cloud calls, pushes or publication were performed for these repairs.

## Historical Task 1 baseline account (not current domain status)

The remainder is a **historical record**, including its test counts, evidence table, different-PID restriction and then-pending gates; it is not a statement of current implementation. Domain failures and fixture inconsistency were repaired in Task 2; reviewed identity, transactional decision/freshness and in-process/reused-runtime resume were addressed in Task 3 with the limits above. Task 4c addresses bounded offline HTTP input/conversation integration; browser, voice, execution-budget and publication gates remain open. Historical Bedrock files were preserved and do not validate these repairs.

### Verdict: fixed-scenario approval/persistence spike only

The real Strands interrupt and persisted resume path are demonstrated for a scripted scenario. **The request-driven product and feasible scheduling contract are not proven and currently fail.** A successful revision increment or `workflow_passed` report is not evidence that the resulting production schedule is valid.

## Evidence boundaries

| Surface | What the evidence supports | What it does not support |
|---|---|---|
| Existing offline suite | Validated structured intake, blocker detection, stable proposal hash, approval/rejection, subprocess resume, selected stale/forged/replay refusals | Interpretation of arbitrary HTTP text, complete browser approval identity binding, concurrency safety, feasible schedules |
| Current HTTP handler | Runs a real local Strands eight-tool fixture to an interrupt | Submitted text reaching intake; it ignores the payload and always uses 90 caps by Friday |
| Stored Bedrock CLI reports | Separate Nova Lite approval/rejection runs recorded on September 10, with different start/resume PIDs and audit event types | Live Bedrock through the browser, current cloud availability, newly repaired domain behavior, valid allocations |
| Browser simulation source | Typed input, browser speech APIs, proposal cards and approval controls | Verified real microphone behavior, implemented hold-to-talk, shop-floor noise robustness |

The stored reports are [bedrock-approval.json](evidence/bedrock-approval.json) and [bedrock-rejection.json](evidence/bedrock-rejection.json). They identify `amazon.nova-lite-v1:0`, `us-east-1`, and canonical proposal hash `3ac965859031098c73eb25ef56d724b0ea2080853961e8957856cef91848b785`. The approval report records revision 2 and one application; rejection records revision 1 and zero applications. These historical files were inspected, not regenerated; no cloud call was made for this correction.

The web handler calls `run_workflow` with its deterministic default. The separate `bedrock_evidence` CLI explicitly selects Bedrock. Do not combine those two surfaces into a claim of live-provider UI verification.

## Reproduced product failures

The new contract tests exercise actual HTTP requests or real planning/approval/store interfaces. All failures are intentional RED assertions, not missing-helper errors or `xfail` markers.

| Contract | Observed failure |
|---|---|
| Distinct texts change intake | `12 polos by Tuesday` creates the same 90-cap Friday order as `90 caps by Friday` |
| Cancellation creates no order | Cancellation creates `RUSH-200` |
| Missing input is a client error | Missing, empty, and whitespace text each return HTTP 200 with a proposal |
| No-conflict order is fully allocated | 12 polos need 2.4 hours; approved schedule allocates zero |
| Standard approved schedule respects each machine | M1 on Friday has 12 hours against 8-hour capacity |
| Impossible order is explicitly refused | An order exceeding the entire modeled calendar returns a plan instead of explicit infeasibility |
| A move removes its origin | A Wednesday booking remains alongside its new Tuesday booking |
| Procurement is not receipt | Approval increases RED-THREAD on hand from 40 to 90 |
| Operator draft matches allocations | Draft says M2 for 12 hours; plan allocates M1 for 8 and M2 for 4 |

The move test uses a separate internally consistent one-booking scenario. The standard fixture also has a modeling inconsistency: `JERSEY-310` declares four hours of work but has six scheduled hours. The capacity test intentionally preserves that shipped fixture; passing it alone will not prove work conservation.

## Approval and rejection wording

Intake is already persisted before the interrupt. Rejection leaves schedule and procurement/inventory unchanged relative to the interrupted state, while retaining the intake order and recording rejection. It does **not** mean “no intake writes” or “the entire shop is unchanged from before the request.” Approval currently applies the reviewed fixture once through the tested path, but that fixture contains the domain defects above. Browser-reviewed identity binding and transactional freshness need separate repair and tests.

The different-PID restriction is enforced by this application's `resume_workflow`, not required by the Strands SDK. The subprocess tests are evidence for this selected persistence path, not a general crash/concurrency guarantee.

## Reproducible local test status

```bash
uv run python -m pytest tests/test_spike.py tests/test_evidence.py -v
# 11 passed

uv run python -m pytest tests/test_web_contract.py tests/test_planning_contract.py -v
# 11 failed: 5 HTTP cases and 6 domain/store cases
```

Both runs are offline. Contract tests bind only ephemeral loopback ports and shut down their servers after each case. The old green suite does not override the new product failures.

## Not yet verified / next gates

- Correct bounded allocation, full work conservation, source/destination moves, finite ordered calendar semantics, and explicit infeasibility.
- Pending procurement distinct from received stock, conditional material availability, and drafts derived from actual allocations.
- Request interpretation, clarification, correction, cancellation, isolated sessions, and exact client-reviewed proposal binding.
- Transactional freshness/concurrency and server-restart recovery beyond the existing subprocess fixture.
- Bedrock through the actual repaired UI, clearly separated from deterministic demo mode; no AgentCore deployment evidence is provided here.
- Real microphone/noise-mode interaction and a synthetic-data shop trial. Browser API presence is not acoustic evidence.
- Required Product Feedback, separately from optional verified friction entries; then independent release review, demo media, and an explicitly authorized publication/submission gate.

No production auth, multi-tenancy, real customer data, real purchasing, or external message delivery is claimed. This Task 1 correction implements none of the repair gates and does not authorize deployments, cloud spending, publication, or changes to Production Orchestrator.
