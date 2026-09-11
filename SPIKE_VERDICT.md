# Spike Verdict — Shop Voice

> Historical spike: September 10, 2026
> Scope correction: Task 1 at baseline `efc5f8c`
> Contest: Build, Ship, Shape: Amazon Developer Hackathon (Alexa+ simulated track + AWS Builder mini challenge)

## Current repair status — Tasks 2–3 (Task 3 review pending)

The bounded domain repair passes 49 planning/validation tests; the original 11 tests also pass. Task 3 adds 36 passing approval/session cases, five passing offline evidence-CLI cases, and 15 restart/recovery-boundary cases (116 passing checks). Five HTTP input cases remain RED. Task 2 independent spec and quality reviews passed; Task 3 independent review remains pending. No new live Bedrock runs were performed.

The repaired planner allocates complete work into compatible free capacity on/before the deadline or refuses infeasible requests. Explicit whole-booking moves remove their source and conserve work. Procurement creates pending tasks rather than received stock; allocations remain conditional on materials. Operator drafts follow the actual allocation. The synthetic JERSEY fixture is now consistent (30 polos, six hours), changing the current proposal hash; historical cloud reports are not current validation.

```bash
uv run python -m pytest tests/test_planning_contract.py tests/test_schedule_validation.py tests/test_spike.py tests/test_evidence.py tests/test_approval_contract.py tests/test_evidence_cli.py -v
# 101 passed
uv run python -m pytest tests/test_web_contract.py -v
# 5 known failures
```

Task 3 binds explicit client-reviewed session/hash to a registered checkpoint, canonical pending SDK state and trusted server configuration. SQLite repeats freshness and terminal checks under `BEGIN IMMEDIATE`; approval commits domain application with the decision, while rejection is terminal and retains intake. Intake now advances revision: the current fixed scenario ends at revision 3 on approval or 2 on rejection, not the historical cloud reports' 2/1. The evidence CLI forwards the new required identity/config arguments and derives expected revisions from the canonical proposal. Both compatibility defects had failing offline tests before repair.

The domain decision still commits before SDK `interruptResponse`, but SDK exceptions now return the committed outcome plus a separate narration warning. Read-only CLI `result` and HTTP `/api/result` recover the session/hash receipt and original commit revision after process death, later intake and missing SDK files. Retries/opposite decisions refuse without duplicate audits. Checkpoints publish through temporary-file replacement; registered metadata plus verified saved pending SDK state recover interrupted publication without reintake. Published malformed/tampered files remain refused. Tests include real process exits after commit/registration, not power-loss durability; DB and SDK are not a distributed transaction, and pre-registration crashes remain outside the recovery gate. See the [approval boundary and local threat model](README.md#approval-boundary-and-local-threat-model): local files/server code are trusted, hashes are not authentication, and the cooperative `fcntl` lock is Linux-tested rather than Windows-portable.

Still outstanding: request interpretation/correction, multiple distinct request workflows, live-provider UI evidence, browser interaction verification, microphone interaction, shop trial, and submission assets. The real web launcher now requires `--runtime-dir` or `SHOP_VOICE_RUNTIME_DIR`, retains it across launches, and binds loopback. A three-process ephemeral-port test starts a review, restarts to approve once, then restarts again to read its committed result. Reset means explicitly selecting a new directory, never clearing the old one.

## Historical Task 1 baseline account (not current domain status)

The remainder is a **historical record**, including its test counts, evidence table, different-PID restriction and then-pending gates; it is not a statement of current implementation. Domain failures and fixture inconsistency were repaired in Task 2; reviewed identity, transactional decision/freshness and in-process/reused-runtime resume were addressed in Task 3 with the limits above. HTTP-input, voice and publication limitations remain outstanding. Historical Bedrock files were preserved and validate neither repair task.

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
