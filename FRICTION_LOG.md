# Friction Log — Shop Voice

This optional working log is **not the mandatory Product Feedback deliverable**. Keep those submissions distinct. The entries below are limited to locally reproduced integration observations; severity describes current integration impact, not a reconstructed historical incident count. No cloud runs were made during this correction.

## 1. Agent progress shares CLI stdout

- **Task:** Consume a Strands workflow result from a subprocess as machine-readable JSON.
- **Steps/evidence:** Run `uv run python -m pytest tests/test_spike.py tests/test_evidence.py -v` and the new HTTP contract suite. Real deterministic workflow runs emit `Tool #N: name` progress to captured stdout. `resume_cli.py` emits its result using `RESULT_JSON=`, and the web handler/test client parse that marker.
- **Expected integration contract:** The caller can reliably identify its structured result independently of progress output.
- **Observed behavior:** Progress and result output share stdout under the current application configuration. This is not evidence that the SDK cannot be configured differently.
- **Severity:** Medium if a caller assumes the entire stream is JSON; the current marker parser handles the observed output.
- **Current workaround:** Parse only the `RESULT_JSON=` record, not the entire stdout stream.
- **Suggestion:** Show machine-readable CLI output and progress/callback configuration together in examples; investigate configurable output before attributing this to an SDK defect.

## 2. Custom model must unwrap tool-result content

- **Task:** Read the canonical proposal hash in the offline custom Strands model.
- **Steps/evidence:** `DeterministicWorkflowModel._proposal_hash_from` in `src/shop_voice/workflow.py` reads `toolResult.content` text blocks, parses JSON, and obtains `content_hash`. The real workflow tests reach the interrupt using that path.
- **Expected integration contract:** A custom model can recover a tool's structured return value using the SDK message envelope.
- **Observed behavior:** In this workflow the Python dict return is encoded as JSON text inside a tool-result content block, rather than exposed directly as `toolResult["content_hash"]`.
- **Severity:** Low integration complexity; no retained evidence supports an exact historical debugging-cycle count.
- **Current workaround:** Parse the JSON text block and validate the extracted hash type.
- **Suggestion:** Include this concrete envelope in custom-model examples. This observation does not claim every possible tool-result content block is JSON text.

## Corrected application/SDK attribution (not SDK incidents)

### Different-PID enforcement is a Shop Voice choice

`resume_workflow` in `src/shop_voice/workflow.py` compares the current PID to the persisted start PID and raises `Resume did not cross a process boundary` if they match. The application deliberately uses a subprocess CLI to demonstrate persisted resume. **Strands does not require this application-added PID check.** The previous recommendation to document it as an SDK requirement was incorrect. Retain cross-process testing as evidence without presenting a same-process refusal as SDK friction.

### Explicit boto3 sessions are optional in the SDK

The installed Strands Bedrock provider declares `boto_session: boto3.Session | None = None` and selects `session = boto_session or boto3.Session()` in `strands/models/bedrock.py`. Default credential-chain behavior is therefore supported. Shop Voice's `_configured_model` chooses to require a profile and region and passes an explicit session; those are **application configuration choices**, not mandatory constructor arguments. The prior claim that ambient credentials cannot be picked up was unsupported and has been removed. No credential or cloud access was needed to inspect this source.

## Excluded pending evidence

The previous Nova Lite calendar-mismatch retry incident is not retained as verified submission friction: the committed sanitized reports contain successful run summaries, not the failed-run trace needed to establish repetition count or failure sequence. The current prompt specifies weekday names and validation lists allowed days, but those source changes alone do not prove the claimed historical incident. Do not restore an exact retry count, severity narrative, or invented steps without a retained, sanitized trace.
