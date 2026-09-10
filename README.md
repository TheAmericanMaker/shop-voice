# Shop Voice

Voice-first assistant for small production shops, built for the **Build, Ship, Shape: Amazon Developer Hackathon** (Alexa+ simulated-experience track + AWS Builder mini challenge).

A shop owner speaks a rush order. The agent orchestrates the full workflow — intake, order queue, inventory, machine capacity, blockers, plan, communication drafts — and stops at a hash-bound human approval gate before any schedule or procurement write. Rejection leaves the shop unchanged; approval applies the exact reviewed plan once. Forged, stale, and replayed decisions fail closed, even across process death.

## Status

**Spike PASSED** — see [SPIKE_VERDICT.md](SPIKE_VERDICT.md) and [issue #1](https://github.com/TheAmericanMaker/shop-voice/issues/1). This repository is private during development; the contest requires a public repo with an open-source license at submission.

## Run the demo

```bash
uv sync --locked
uv run shop-voice-demo
# open http://127.0.0.1:8765
```

Speak or type a rush order (e.g. "90 caps by Friday, rush"), then approve or reject the proposal. The resume path runs in a genuinely fresh process.

## Tests

```bash
uv run pytest -q
```

## Prior-work disclosure

Shop Voice is fresh code for this contest. The domain (small embroidery/decorated-apparel production shops) and the governance pattern (hash-bound approval, restart-safe resume) are informed by the author's earlier [Production Orchestrator](https://github.com/TheAmericanMaker/production-orchestrator) work; no code, prompts, UI, assets, schema, data, or fixtures are reused.

## License

Apache-2.0.
