# Demo script — working draft

> **Archived:** drafts for a hackathon entry that was never submitted; kept as a historical record.

**Not recorded or published.** Target a narration-only screen demo shorter than three minutes. Preserve time for actual UI transitions; measure the finished export rather than assuming this timing. Do not claim microphone input when the capture uses typing. Obtain approval before a public upload.

Each captured segment must show its provider mode. A deterministic offline segment is acceptable only when labelled as such; it must not masquerade as live Bedrock. For live capture, freeze a verified model/configuration and source revision first. Do not select only successful takes and infer reliability from them.

| Target beat | Visual / screen action | Narration |
|---|---|---|
| 0:00–0:15 | App title and a rush-order request; caption **Simulated Alexa+ experience** | “Can we fit this rush order? In a busy shop, a confident answer is not enough. The work has to fit, and the operator needs to approve what changes.” |
| 0:15–0:35 | Type `Can we do 12 polos by Tuesday`; show read-only preview and fixed-calendar label | “Shop Voice starts with a question, not an order. This feasibility inquiry leaves the shop's orders, schedule and procurement unchanged. This demo uses a small, synthetic shop calendar.” |
| 0:35–0:58 | New conversation; explicit create for 12 polos; show current terms and proposal | “Now I explicitly create a draft. Shop Voice checks compatible machine capacity and prepares the proposed schedule. The intake is labelled as a draft. It is not an accepted job.” |
| 0:58–1:18 | Correct quantity to 10 before approval; linger on current draft and changed review | “The customer changes the quantity to ten. The draft and plan update together. The earlier review is no longer valid, so an old approval cannot authorize these new terms.” |
| 1:18–1:40 | Show exact current terms, then approve; display committed result | “I review the current product, quantity and deadline, then approve this plan. The application checks the exact proposal and current shop state before applying it. Procurement remains a pending task, not stock magically received.” |
| 1:40–2:02 | Restart the real server with the same runtime; restore recorded outcome | “If the server restarts, the recorded decision remains available. A retry cannot apply the same decision twice. Recovery reports what committed, rather than trusting a new model narration.” |
| 2:02–2:22 | Separate inquiry for 1,000 polos; show genuine infeasibility, not a clarification | “When the work cannot fit, the planner refuses it. A clarification or model error is not the same as this feasibility result. We test those paths separately.” |
| 2:22–2:42 | Architecture card: browser → supervised worker → Bedrock / Strands → deterministic planning / SQLite; approval boundary highlighted | “Bedrock handles model inference. Strands drives the tool loop and interrupt. Deterministic code owns feasibility, and SQLite owns the committed decision. Model text never becomes permission to execute.” |
| 2:42–2:55 | Closing screen; visible limitations, name and tagline | “Shop Voice is a simulated Alexa+ experience—not a deployed Alexa service. Typed input is available; noisy-shop speech testing is still open. Know what fits. Approve what changes.” |

## Capture acceptance

- Use a fresh synthetic runtime, preserving the fixed fixture dates in the UI.
- Confirm every visible card and result matches the actual requested terms.
- Do not show a request promoted from inquiry to create as a successful interpretation.
- Do not show an unsupported clarification as a successful infeasibility check.
- A reject or Stop beat may replace another beat only after the exact captured path is verified. Stop does not undo a committed decision.
- Keep account identifiers, AWS profiles, credentials, private runtime paths and diagnostic logs out of the capture.
- No camera or music is needed. If using generated narration, verify the voice/model license permits the public contest use before rendering.
- After assembly, inspect a frame from every beat in the final export; check narration alignment and total duration. A script is not video evidence.
