# Friction Log — Shop Voice

SDK and tooling friction observed during the Sep 10–22, 2026 build. It was drafted for a hackathon entry that was never submitted; the related [Product Feedback draft](docs/archive/submission/PRODUCT_FEEDBACK.md) is archived. Each entry uses six fields. Severity describes observed integration impact, not an invented incident count.

## 1. Separate structured worker results from narration

1. **Specific task attempted:** Consume a Strands workflow result through a supervised subprocess as an authoritative HTTP response.
2. **Steps taken:** Exercise real SDK tool loops and HTTP workers in `tests/test_worker_result_channel.py` and `tests/test_provider_http.py`, including model narration that emits forged `RESULT_JSON=` markers before and after the genuine CLI marker.
3. **Expected versus actual:** The application initially parsed mixed stdout. Model-authored marker text could be mistaken for the authoritative result, even reporting the opposite of the durable decision. This was an application transport defect, not evidence that Strands cannot configure progress output differently.
4. **Severity:** High for the original API outcome misreporting; SQLite authorization was not bypassed by the reproduction.
5. **Workaround used:** A parent-owned private result channel now separates structured worker output from narration. Decision responses are validated against the exact SQLite receipt and requested decision. CLI markers remain display compatibility only; HTTP does not trust them.
6. **Actionable suggestion:** Include an SDK example pairing callback/progress configuration with a distinct application result channel, and explicitly warn against treating model stdout as an authenticated result protocol.

## 2. Decode structured tool returns from message content

1. **Specific task attempted:** Recover the canonical proposal hash in the offline custom Strands model.
2. **Steps taken:** Inspect the message envelope and exercise `DeterministicWorkflowModel._proposal_hash_from` in `src/shop_voice/workflow.py` through real tool-loop tests, including `tests/test_spike.py`.
3. **Expected versus actual:** The Python dictionary return arrives as JSON text in a `toolResult.content` block in this workflow, rather than as a direct `toolResult["content_hash"]` field.
4. **Severity:** Low integration complexity. No retained evidence supports a precise historical debugging-cycle count.
5. **Workaround used:** Parse the text block as JSON and validate the resulting hash type. Do not assume all possible tool-result content blocks contain JSON.
6. **Actionable suggestion:** Show a concrete tool-result envelope and value-extraction example alongside custom-model documentation.

## 3. Prompt-only JSON formatting is not a reliability guarantee

1. **Specific task attempted:** Extract a bounded draft patch from a real Bedrock model without executing tools or accepting free-form prose.
2. **Steps taken:** Run the browser/HTTP path and a bounded direct SDK diagnosis. The original prompt and a line-wrapped stronger instruction produced fenced JSON; the exact unwrapped instruction supported the recorded sequence in `evidence/live-http-2026-09-11.json`.
3. **Expected versus actual:** The parser expects one raw JSON object. The model can emit Markdown fences despite an explicit JSON-only instruction. A successful prompt variant in one run does not establish general format compliance. Later continuation probes reproduced the limitation; those must remain separately labelled until their evidence is committed.
4. **Severity:** Medium for the prototype: the operation fails closed but a valid request can produce a retryable error instead of a useful response.
5. **Workaround used:** Preserve strict parsing and bounded inference; make raw-output instructions explicit; separate offline tests from live evidence. No silent fallback or fence stripping. The reliability issue is not claimed resolved.
6. **Actionable suggestion:** Document tested constrained-output options and their supported models, with explicit limitations on prompt-only JSON compliance and examples covering bare-field conversational corrections.

## Attribution corrections and exclusions

- Cross-process resume is tested because this application needs restart evidence. Strands does not require different PIDs, and current application authorization does not depend on PID inequality.
- Explicit named AWS profiles are optional. Current configuration supports the normal boto3 credential chain. A private profile requirement was an earlier application choice, not an SDK requirement.
- A procurement task is not inventory receipt; fixture and planner repairs are application defects, not Bedrock or Strands incidents.
- The old Nova calendar-mismatch retry narrative remains excluded: successful historical summaries alone do not prove an exact failed-call count or failure sequence. Do not restore an unsupported severity narrative or reconstructed trace.
