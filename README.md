# Shop Voice

A **fixed-scenario workflow spike** for a voice-first small-production-shop assistant, built for the **Build, Ship, Shape: Amazon Developer Hackathon** (Alexa+ simulated-experience track + AWS Builder mini challenge).

The local demo runs a scripted 90-cap Friday order through a real Strands eight-tool loop, SQLite persistence, and a human interrupt. It is not yet a request-driven production planner: the HTTP start handler ignores submitted text, including alternate orders and cancellation.

## Status

**Approval/persistence spike demonstrated; product repair gates not passed.** See [SPIKE_VERDICT.md](SPIKE_VERDICT.md) for evidence scope and known failures.

- Intake writes an order before approval. Rejecting a proposal leaves the schedule and procurement/inventory unchanged **from the interrupted state**; it does not undo intake or mean there were no writes.
- The browser now sends the displayed proposal's full hash and session identity. Offline checks exercise exact review binding, SQLite decision races, terminal rejection, stale-state refusal, in-process/fresh-process resume, and server reconstruction with the same runtime directory. Browser rendering and live-provider behavior are not established by these tests.
- The repaired bounded domain passes 49 planning/validation tests: complete feasible allocations or explicit refusal, exact source-removing moves, pending procurement without received stock, and allocation-derived drafts. The original 11 tests, 36 approval/session tests, five offline evidence-CLI tests, and 15 restart/recovery-boundary cases also pass (116 passing checks); five HTTP-input cases remain RED. Task 3 changes still require independent review.
- The corrected synthetic fixture and revision-advancing intake change current proposal hashes. Historical Bedrock reports below were not regenerated and do not validate the repaired planner or approval boundary.
- Stored [Bedrock approval](evidence/bedrock-approval.json) and [rejection](evidence/bedrock-rejection.json) reports cover separate fixed-scenario CLI runs. They are **not live Bedrock UI evidence**, nor proof of schedule feasibility. The current web route uses the offline deterministic model.
- Speech recognition/synthesis are browser-dependent simulation features. The noise toggle changes guidance only; hold-to-talk and real-shop acoustic reliability are not verified.

Publication remains a separate approval gate; this repair task does not authorize a public-repository change or submission. Required Product Feedback is separate from the optional [friction log](FRICTION_LOG.md); neither is complete submission evidence here.

## Run the fixed-scenario demo

```bash
uv sync --locked
uv run python -m shop_voice.web --runtime-dir "$HOME/.local/state/shop-voice/demo"
# open http://127.0.0.1:8765
```

The page accepts typed or browser-transcribed text but currently runs the same fixture regardless. Approve/reject demonstrates persistence and a subprocess resume, **not a request-driven scheduling recommendation**. Repeating the fixture in the same shop refuses the duplicate order rather than replacing the prior session. The launcher requires an explicit persistent directory (`--runtime-dir`, or `SHOP_VOICE_RUNTIME_DIR`) and prints its path. Restart with the same command to retain reviews and results. Reset is explicit and non-destructive: select a new empty runtime directory; the launcher never clears an existing shop. It binds only to `127.0.0.1`; `SHOP_VOICE_PORT` defaults to 8765 (0 requests an ephemeral port, which is printed). No real purchasing or message sending occurs.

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

SQLite registration is authoritative checkpoint metadata. Publication writes a flushed temporary file then uses `os.replace`, with a persisted publication marker. If the process dies after registration or publication fails, repeating start can recover the original session/hash without reintake, after verifying the saved pending SDK interrupt and normal canonical/config/freshness checks. Publication errors include the session/hash. An existing malformed or mismatching published file is refused, never silently overwritten. For a partial **unpublished** file only, explicitly recover using the operator-owned Python entry point:

```bash
uv run python -c 'from pathlib import Path; from shop_voice.workflow import run_workflow; print(run_workflow(Path("/path/to/runtime"), recover_checkpoint=True))'
```

Valid JSON that disagrees with the registered binding remains refused even with this flag. These tests cover process interruption, atomic publication failure and recovery, not power loss or a distributed DB+SDK transaction. Death before registration (for example during intake/model execution) remains outside this recovery gate. SDK narration is not automatically replayed.

This is a **trusted local-files, single-operator demo**, not authentication or multi-tenancy. Hashes detect mismatches; they are not signatures, credentials, or proof that a human reviewed every field. Anyone able to edit the DB and runtime files or execute trusted server code is outside the protection boundary. Keep those files/configuration private and the HTTP server on loopback; loopback alone is not an authorization system. The cooperative runtime-wide lock uses POSIX `fcntl.flock`, tested on Linux, and is not Windows-portable. It protects SDK files only among cooperating processes, while SQLite independently serializes decisions. No production auth, malicious-local-writer resistance, or distributed filesystem guarantees are claimed.

## Tests

```bash
# Existing spike/evidence checks (offline)
uv run python -m pytest tests/test_spike.py tests/test_evidence.py -v

# Domain repair checks (offline, passing)
uv run python -m pytest tests/test_planning_contract.py tests/test_schedule_validation.py -v

# Approval/session safety and offline evidence-CLI compatibility
uv run python -m pytest tests/test_approval_contract.py tests/test_restart_recovery.py tests/test_recovery_boundaries.py tests/test_evidence_cli.py -v

# HTTP input regressions: five cases remain intentionally RED
uv run python -m pytest tests/test_web_contract.py -v

# Full suite includes those known failures; it is not currently green
uv run python -m pytest -q
```

The HTTP/domain contract tests use real ephemeral loopback servers and isolated SQLite stores. Approval tests also inject state races and SDK failures. Restart checks launch three separate real `shop_voice.web` processes on ephemeral loopback ports with the same persistent runtime (flag and environment forms); each process is stopped in `finally`. Separate fresh interpreters exit immediately after domain commit or session registration to verify public result/start recovery. Evidence-CLI tests intercept cloud boundaries to check argument passing, or substitute deterministic provider constants and execute the actual CLI subprocess; temporary reports identify that offline provider. None calls Bedrock or hides defects with `xfail`. Historical evidence files remain unchanged.

## Prior-work disclosure

Shop Voice is fresh code for this contest. The domain (small embroidery/decorated-apparel production shops) and the governance pattern (hash-bound approval, restart-safe resume) are informed by the author's earlier [Production Orchestrator](https://github.com/TheAmericanMaker/production-orchestrator) work; no code, prompts, UI, assets, schema, data, or fixtures are reused.

## License

Apache-2.0.
