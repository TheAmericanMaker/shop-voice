# Judge testing instructions

> **Archived:** drafts for a hackathon entry that was never submitted; kept as a historical record.

**Shop Voice is a simulated Alexa+ experience, not an Alexa deployment.** This path runs locally in a browser. The default demo uses deterministic interpretation and a real Strands tool loop; it does not require AWS credentials, spend money, purchase materials, or send messages.

## Prerequisites and setup

Tested on Linux. Python 3.11 or newer and [uv](https://docs.astral.sh/uv/) are required. The runtime uses POSIX file locking; native Windows support is not claimed. Node.js is required only for the JavaScript contract tests, not to launch the application. Use a Chromium-family browser for the demonstrated UI; microphone support varies.

After cloning the private repository with granted access, from its root:

```bash
uv sync --locked
uv run python -m shop_voice.web --runtime-dir /tmp/shop-voice-judge-demo
```

Open the loopback URL printed by the launcher (normally `http://127.0.0.1:8765`). Use a new runtime-directory name for a fresh synthetic shop. Restarting with the same directory preserves its state; **New conversation does not reset the shop**. Do not delete an existing runtime to recover an uncertain operation.

The sample calendar is fixed to **September 7–11, 2026**. “Tuesday” means September 8 in this fixture, not the next Tuesday relative to the current date.

## Offline demonstration sequence

Mute spoken replies if desired. Type the following; microphone use is optional.

1. **Inquiry:** `Can we do 12 polos by Tuesday` — a read-only feasibility preview, not an order. Canonical orders/schedule/procurement are unchanged; conversation metadata may be stored.
2. Select **New conversation**. Enter `Create an order for caps` — asks for missing quantity and deadline in offline mode. Enter `20 by Friday` — completes the same draft and prepares a proposal.
3. Before deciding, enter `Actually make that 12 polos by Tuesday` — changes the same draft and replaces the review identity. Inspect the displayed product, quantity, deadline, schedule changes and procurement tasks.
4. Select **Reject** — no schedule or procurement application. The labelled draft intake remains; rejection does not erase the earlier intake.
5. Select **New conversation**. Enter `Create an order for 8 polos by Tuesday`. Inspect the proposal and select **Approve** — the exact approved plan is applied once. Inventory is not increased by a pending procurement task.
6. Stop the server with Ctrl+C, restart with the same command, and reload the browser — restore the recorded conversation/outcome. Do not interpret a historical receipt as permission to apply again.
7. Select **New conversation**. Enter `Can we fit 1000 polos by Monday` — an infeasible read-only request must not create an order or authorize approval.

**Stop this operation** cancels only its own in-flight worker. A committed decision remains committed; Stop does not undo it. Offline work can finish too quickly for a manual Stop demonstration. Do not add artificial delay and present it as live provider latency.

## Verification commands

```bash
uv run python -m pytest -q -o addopts='' --tb=short
uv run python -m ruff check .
uv run python -m ruff format --check .
```

The tests use synthetic data and SDK doubles where documented. Test success is not evidence of live speech recognition or general natural-language understanding.

## Optional live Bedrock mode

Live mode is optional for judge setup and requires the operator's own authorized AWS credentials and Bedrock model access. **No AWS credentials are included in this repository or required for the offline sequence.** Live requests can incur AWS charges.

```bash
uv run python -m shop_voice.web \
  --runtime-dir /tmp/shop-voice-judge-bedrock \
  --provider bedrock --model-id amazon.nova-lite-v1:0 --aws-region us-east-1
```

Use a separate runtime. Provider configuration is bound on first launch and cannot be switched silently. An omitted profile uses the normal AWS credential chain. Do not paste credentials into the app, chat, or submission instructions.

Nova Lite currently has recorded formatting and intent-classification failures on some valid utterances; the adapter refuses them rather than weakening validation or silently falling back. See [readiness](READINESS.md), current evidence, and README for the latest model evaluation. The offline sequence above is not a promise that every utterance passes the live model.
