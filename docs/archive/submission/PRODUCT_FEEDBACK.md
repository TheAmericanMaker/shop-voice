# Product Feedback — draft for owner approval

> **Archived:** drafts for a hackathon entry that was never submitted; kept as a historical record.

This is the **required Product Feedback draft**, separate from optional friction entries. It describes observed implementation work, not a claim that the owner personally experienced every step. Reconcile the final tool list and approve the wording before submission.

## Amazon Bedrock / Amazon Nova

1. **What we used and why.** Amazon Bedrock provides real model inference for bounded request interpretation and the Strands workflow. The recorded initial live runs used `amazon.nova-lite-v1:0` in `us-east-1`. The app supports operator-owned provider configuration; HTTP clients cannot choose a model or AWS profile.
2. **What worked well.** The AWS credential chain and streaming SDK interface worked in real browser-to-worker runs. We exercised a synthetic polos inquiry, creation, correction, rejection, approval and receipt recovery, with strict deterministic checks around model output. These are bounded observations, not a general reliability claim.
3. **What needs work.** Valid bounded requests sometimes produced Markdown-fenced JSON despite explicit raw-JSON instructions. Some capacity inquiries were interpreted as create intent. Temperature zero did not eliminate variation. Our parser and grounding checks refused these results, but the customer experience still suffers. We need more reliable constrained output and intent preservation without silently repairing model output.
4. **Onboarding.** A direct SDK streaming probe separated account/model access from application parsing errors. The first live HTTP failure was a format mismatch, not an authentication failure. Testing SDK doubles alone did not reveal that failure. We now keep offline integration evidence separate from live model evidence.
5. **Would we use it again?** Proposed answer: **Yes**, for managed inference with explicit output validation, measured model selection and a bounded execution budget. This is not an endorsement of the current model for every required utterance; the live reliability gate remains open.

## Strands Agents SDK

1. **What we used and why.** Strands runs the tool loop, invokes application tools, exposes the approval interrupt, and persists SDK session state for resume. We also implement a deterministic SDK model for reproducible offline execution of the real tool loop.
2. **What worked well.** Real interrupts and fresh-process resume can be exercised offline. This let us test approval/rejection, stale state, exact proposal binding and recovery without paying for a model on every test. The application keeps SQLite as the authority for committed decisions.
3. **What needs work.** Integration examples would benefit from showing machine-readable subprocess results separately from narration/progress, concrete JSON-in-text tool-result envelopes, and the distinction between cooperative hook budgets and hard worker termination. These are integration needs, not proof the SDK lacks alternative configuration.
4. **Onboarding.** The deterministic model was useful for learning the event envelope and tool loop. Tool returns needed to be decoded from text content blocks. Restart behavior required real separate-process tests; same-process resume was not sufficient evidence of crash recovery.
5. **Would we use it again?** Proposed answer: **Yes**, with application-owned transaction, approval and supervision boundaries. SDK narration must not override a durable decision receipt, and persistent SDK state is not itself authorization.

## boto3 / botocore

1. **What we used and why.** AWS sessions, Bedrock clients, stream transport configuration, and diagnostic event observation for bounded live verification.
2. **What worked well.** The standard credential chain avoids hardcoded secrets or a mandatory named profile. Client timeout/retry settings can be explicit.
3. **What needs work.** Raw provider exceptions can contain private profile or resource details. Our public API sanitizes provider failures while keeping retryable transport failures distinct from durable domain refusals. This is an application responsibility rather than an SDK vulnerability claim.
4. **Onboarding.** Existing AWS access supported a small authenticated preflight followed by model transport verification. No credentials were stored in the repository.
5. **Would we use it again?** Proposed answer: **Yes**, with least-privilege access, explicit timeouts and sanitized diagnostics.

## Browser speech recognition and speech synthesis APIs

1. **What we used and why.** Optional browser microphone input and spoken replies for the simulated Alexa+ interface; typed input remains available.
2. **What worked well.** Text-based interaction and on-screen approval can be tested independently of microphone availability. These do not establish acoustic performance.
3. **What needs work.** Browser support and recognition behavior vary. The machines-running toggle is guidance, not noise suppression. Hold-to-talk and actual embroidery-machine noise performance have not been accepted.
4. **Onboarding.** UI integration exists, but quiet-room and noisy-shop trials on the intended device remain a separate validation task. Do not replace this answer with an invented hands-free success story.
5. **Would we use it again?** Proposed answer: **Conditionally**, as a progressive enhancement with a text fallback, after device-level testing.

## Development and verification tools

Python/SQLite implement deterministic planning and transaction safety; pytest and Ruff check code behavior and style. Node executes the embedded JavaScript contract harness. Playwright with Chromium exercises the actual UI. Git/GitHub and uv provide versioned source and locked dependencies. Hermes assists implementation and review; no Hermes runtime integration is claimed in the submitted product.

For these tools: the useful onboarding path was locked installation, a deterministic test loop and real process/browser probes. The main limitation was evidence coverage: mocks cannot prove cloud output quality, and browser automation cannot prove microphone performance. Proposed reuse answer: **Yes**, with separate test layers and clearly labelled results. The final entrant should confirm this inventory and any additional development tools before submission.

## AWS Builder answer

Shop Voice uses **Amazon Bedrock** for model inference and the **Strands Agents SDK** for the tool loop and approval interrupt. Python owns grounded interpretation checks and feasibility, SQLite owns atomic decisions and receipts, and a supervised worker bounds HTTP execution. The browser presents current terms for explicit approval. The default offline mode uses a deterministic SDK model for credential-free judging; separate committed evidence records genuine Bedrock execution. We do not claim AgentCore, a hosted Alexa deployment, or additional AWS services.

## Optional feature requests — separate from required answers

| Description | Why it matters | Priority |
|---|---|---|
| Clear, versioned examples of constrained JSON extraction and disagreement handling for Nova through the SDK | Reduces formatting failures and incorrect intent promotion in safety-gated request flows | Important |
| End-to-end example separating narration from a trusted subprocess result channel | Prevents model-generated marker text from impersonating authoritative application results | Important |
| Document hard process cancellation separately from cooperative model/tool hooks | Avoids reporting an operation as stopped while a blocked worker can still write | Important |
| Show actual tool-result content envelopes in custom-model examples | Makes structured-value extraction less error-prone | Nice-to-have |
