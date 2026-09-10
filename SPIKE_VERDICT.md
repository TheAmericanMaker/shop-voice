# Spike Verdict — Shop Voice

> Date: September 10, 2026
> Repo: https://github.com/TheAmericanMaker/shop-voice (private)
> Issue: shop-voice#1
> Contest: Build, Ship, Shape: Amazon Developer Hackathon (Alexa+ simulated track + AWS Builder mini challenge)

## Verdict: PASS

The load-bearing workflow is proven end to end with fresh code. The concept can win and be demonstrated.

## What was proven

| Spike requirement | Result |
|---|---|
| One real input enters the system | Spoken/typed rush order (90 caps by Friday) → validated intake |
| Agent plans and executes meaningful actions | Real Strands eight-tool loop: intake, orders, inventory, capacity, blockers, proposal, drafts, apply |
| State survives more than one step | SQLite store + FileSessionManager session + checkpoint file |
| Human approval point works | Real `BeforeToolCallEvent` interrupt before `apply_production_plan` |
| Judge-visible evidence | Tool trail, proposal hash, audit chain, revision numbers, process boundary |

## Verified over real HTTP

- `POST /api/start` → interrupt raised, proposal `plan-3ac965859031`, both blockers real (RED-THREAD short 50; Friday 6h scheduled + 12h new > 16h capacity), coordinated plan (move JERSEY-310, split RUSH-200 across M1/M2, procure 50 RED-THREAD)
- `POST /api/decide {"decision":"reject"}` → revision 1, zero applications
- `POST /api/decide {"decision":"approve"}` → revision 2, exactly one application, 5 audit events
- Replay approve → refused: `Domain state changed after the interrupt checkpoint`
- Resume runs in a genuinely fresh process (subprocess CLI), proving restart-safe approval

## Tests

9 tests passing: intake validation, unknown-product rejection, both blockers, stable proposal hash, reject-leaves-unchanged, approve-exactly-once, stale-state refusal, forged-hash refusal, replay refusal. Ruff clean, formatted.

## What the spike deliberately did NOT do

- No Bedrock/AgentCore integration yet (AWS Builder mini challenge needs it; deterministic local model for now)
- No real speech-to-text (browser SpeechRecognition API in the UI; typed fallback)
- No MCP server (the Alexa+ simulated-experience path exempts it)
- No production auth, multi-tenancy, or real customer data

## Next steps (full build, gated)

1. Register for the hackathon; request $150 AWS credits (form due Oct 21 12pm PT).
2. Bedrock (Nova Lite) evidence runs for both paths; AgentCore deployment evidence.
3. Polish the voice UI (speech synthesis, cards/carousels per the rules' "media support" creative example).
4. Friction log entries (up to 10% judging bonus).
5. Demo video <3 min, public repo flip at submission, product feedback per tool.

## Kill conditions

- If the voice simulation is not convincingly demoable by Oct 10, fall back to typed-conversation UI (already built).
- If Bedrock/AgentCore evidence cannot be produced by Oct 16, submit with the deterministic local model and document the AWS Builder mini challenge honestly.
