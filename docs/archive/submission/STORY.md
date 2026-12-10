# Shop Voice — draft submission story

> **Archived:** drafts for a hackathon entry that was never submitted; kept as a historical record.

**Not published. Reconcile this draft with the final demo and evidence before pasting.**

## Know what fits. Approve what changes.

A rush order arrives while the shop is already busy. The question is not just whether an assistant can understand the request. It is whether the work fits—and whether the operator can see and approve every proposed change before the schedule moves.

Shop Voice is a **simulated Alexa+ experience for small production shops**, built as a local browser application. It focuses on one workflow: ask about a rush order, clarify or correct the request, review a feasible plan, then approve or reject it.

## What it does

An inquiry is read-only to the canonical shop. An explicit create request can reserve labelled draft intake, but that is not an accepted job. The operator sees the product, quantity, deadline and proposed changes before deciding.

Corrections replace the review identity so an old approval cannot authorize a new plan. Rejection retains the draft intake but does not apply schedule or procurement changes. Approval applies the exact reviewed plan once. A recorded receipt can be recovered after the server restarts.

The fixture is intentionally small: caps and polos on a fixed September 7–11, 2026 calendar. Pending procurement is not inventory receipt. Shop Voice does not purchase materials or send customer messages.

## How it is built

Amazon Bedrock supplies model inference. Strands runs the tool loop and approval interrupt. Deterministic Python validates request fields, feasibility and proposed changes; SQLite commits decisions and domain updates atomically. A supervised subprocess bounds each HTTP operation. Model narration is kept separate from authoritative results.

The repository also includes a credential-free offline mode using a deterministic model through the real Strands workflow. That makes the approval and recovery behavior reproducible without pretending an offline run is cloud evidence.

## What the build taught us

A convincing assistant response is not the same as a feasible schedule. A content hash is not proof that a human saw the current terms. A model can even emit text that looks like a machine-readable result. Those are application boundaries to enforce, not requests to put in a prompt.

Live testing also exposed limits that offline doubles could not show: fenced JSON and incorrect intent classification on valid requests. The adapter refuses disagreements rather than inventing an order or silently falling back. Current live reliability findings remain part of the evidence, not something hidden from the demo.

## Scope and next steps

This is a simulated experience, not a deployed Alexa Skill or MCP server. Browser speech features are experimental; typed input and visible approval are available. No noisy-shop microphone reliability or production authentication is claimed.

The next product gate is dependable interaction across the supported requests, followed by a trial on the intended device with real machine noise. The aim is a useful shop assistant whose decisions remain inspectable and under the operator's control.

**Track:** Alexa+ simulated experience. **Mini challenge:** AWS Builder, using Bedrock and Strands. **Repository:** private GitHub, to be shared with the judging team under the event's private-repository option.
