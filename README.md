# Shop Voice

A **fixed-scenario workflow spike** for a voice-first small-production-shop assistant, built for the **Build, Ship, Shape: Amazon Developer Hackathon** (Alexa+ simulated-experience track + AWS Builder mini challenge).

The local demo runs a scripted 90-cap Friday order through a real Strands eight-tool loop, SQLite persistence, and a human interrupt. It is not yet a request-driven production planner: the HTTP start handler ignores submitted text, including alternate orders and cancellation.

## Status

**Approval/persistence spike demonstrated; product repair gates not passed.** See [SPIKE_VERDICT.md](SPIKE_VERDICT.md) for evidence scope and known failures.

- Intake writes an order before approval. Rejecting a proposal leaves the schedule and procurement/inventory unchanged **from the interrupted state**; it does not undo intake or mean there were no writes.
- Existing offline tests exercise approval, rejection, fresh-process resume, and selected stale/forged/replay refusals. They do not establish a complete browser approval contract: the browser sends only a decision, not the displayed proposal hash/session identity.
- The repaired bounded domain passes 49 planning/validation tests: complete feasible allocations or explicit refusal, exact source-removing moves, pending procurement without received stock, and allocation-derived drafts. Alongside the 11 original tests, 60 checks pass; five HTTP-input cases remain RED. Domain correctness does not establish the still-incomplete browser approval/concurrency contract.
- The corrected synthetic fixture changes current proposal hashes. Historical Bedrock reports below were not regenerated and do not validate the repaired planner.
- Stored [Bedrock approval](evidence/bedrock-approval.json) and [rejection](evidence/bedrock-rejection.json) reports cover separate fixed-scenario CLI runs. They are **not live Bedrock UI evidence**, nor proof of schedule feasibility. The current web route uses the offline deterministic model.
- Speech recognition/synthesis are browser-dependent simulation features. The noise toggle changes guidance only; hold-to-talk and real-shop acoustic reliability are not verified.

Publication remains a separate approval gate; this repair task does not authorize a public-repository change or submission. Required Product Feedback is separate from the optional [friction log](FRICTION_LOG.md); neither is complete submission evidence here.

## Run the fixed-scenario demo

```bash
uv sync --locked
uv run python -m shop_voice.web
# open http://127.0.0.1:8765
```

The page accepts typed or browser-transcribed text but currently runs the same fixture regardless. Approve/reject demonstrates persistence and a subprocess resume, **not a usable scheduling recommendation**. No real purchasing or message sending occurs.

## Tests

```bash
# Existing spike/evidence checks (offline)
uv run python -m pytest tests/test_spike.py tests/test_evidence.py -v

# Domain repair checks (offline, passing)
uv run python -m pytest tests/test_planning_contract.py tests/test_schedule_validation.py -v

# HTTP input regressions: five cases remain intentionally RED
uv run python -m pytest tests/test_web_contract.py -v

# Full suite includes those known failures; it is not currently green
uv run python -m pytest -q
```

The contract tests use real ephemeral loopback HTTP servers and isolated SQLite stores. They do not call Bedrock, replace production behavior with mocks, or hide defects with `xfail`.

## Prior-work disclosure

Shop Voice is fresh code for this contest. The domain (small embroidery/decorated-apparel production shops) and the governance pattern (hash-bound approval, restart-safe resume) are informed by the author's earlier [Production Orchestrator](https://github.com/TheAmericanMaker/production-orchestrator) work; no code, prompts, UI, assets, schema, data, or fixtures are reused.

## License

Apache-2.0.
