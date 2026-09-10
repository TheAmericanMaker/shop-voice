# Friction Log — Shop Voice

> Format per the hackathon rules: task attempted, steps taken, expected vs. actual result, severity, workaround, suggestion. Entries are real friction from this build, in the order encountered.

## 1. Nova Lite loops on calendar-format mismatch

- **Task:** Run the eight-tool workflow on Amazon Bedrock (Nova Lite) with a customer message saying "by Friday".
- **Steps:** Prompted the model with "Today is 2026-09-10" plus a weekday-named deadline; intake validates `requested_day` against weekday names.
- **Expected:** Model extracts "Friday" and calls intake once.
- **Actual:** The model converted "Friday" to a date string, intake rejected it, and the model retried the same wrong call 160+ times until the run failed. The intake error message said only "Unknown day: <value>", so the model had no signal about the expected format.
- **Severity:** High (blocked the first live Bedrock run).
- **Workaround:** Two fixes: the intake error now lists the valid days, and the prompt states the calendar uses weekday names only.
- **Suggestion:** Tool error messages should name the accepted value format. A model cannot recover from a validation error that does not describe the valid input space.

## 2. Strands tool results are JSON text blocks, not dicts

- **Task:** Read the proposal hash out of the `propose_schedule` tool result inside a deterministic Strands model.
- **Steps:** Assumed `toolResult` would be the returned dict; looked up `content_hash` directly.
- **Expected:** `toolResult["content_hash"]` present.
- **Actual:** `toolResult` is `{"toolUseId", "status", "content": [{"text": "<json string>"}]}`. The dict is serialized inside a text block.
- **Severity:** Medium (one debugging cycle).
- **Workaround:** Parse the text block as JSON, then read the field.
- **Suggestion:** Document the toolResult envelope shape prominently in the SDK's tool-calling guide; it is the first thing a custom model implementation must handle.

## 3. Strands logs pollute CLI stdout

- **Task:** Emit machine-readable JSON from a CLI that runs a Strands agent.
- **Steps:** Printed the result dict as JSON on stdout.
- **Expected:** Callers parse stdout as JSON.
- **Actual:** Strands prints "Tool #N: name" lines and the model's final text to stdout, so the JSON was not the only content on the stream.
- **Severity:** Medium (broke subprocess parsing in tests and the web server).
- **Workaround:** Emit results on a marker line (`RESULT_JSON=...`) and parse for the marker.
- **Suggestion:** Route agent/tool progress to stderr (or a logger) so stdout stays clean for callers.

## 4. Resume must cross a real process boundary

- **Task:** Test the restart-safe resume path in-process.
- **Steps:** Called `run_workflow` then `resume_workflow` in the same pytest process.
- **Expected:** Resume works.
- **Actual:** Resume refuses with "Resume did not cross a process boundary" — by design, the checkpoint records the start PID and resume must differ.
- **Severity:** Low (design working as intended; the surprise was the test shape).
- **Workaround:** Tests and the web server run resume via a subprocess CLI.
- **Suggestion:** Name this requirement in the SDK's interrupt/checkpoint docs so first-time users expect it.

## 5. BedrockModel needs an explicit boto3 session

- **Task:** Wire the Bedrock provider into the workflow.
- **Steps:** Tried constructing `BedrockModel` with just a model id.
- **Expected:** Ambient credentials are picked up.
- **Actual:** The constructor takes a `boto_session`; profile and region must be chosen explicitly.
- **Severity:** Low (one lookup).
- **Workaround:** Build `boto3.Session(profile_name=..., region_name=...)` and pass it in.
- **Suggestion:** Show the boto3-session construction in the BedrockModel docstring example; explicit is good, but the example saves the lookup.
