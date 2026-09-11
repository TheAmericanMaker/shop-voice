"""Voice-simulation web app: the Alexa+ simulated experience.

A single-page app that simulates a voice conversation with Shop Voice. The
user speaks (or types) a rush order; the agent orchestrates the workflow and
stops at the approval gate. The page shows the tool trail, the proposal, the
interrupt, and the audit chain, with reject and approve paths.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from shop_voice.conversation import ConversationStatus, Intent
from shop_voice.conversation_workflow import INTERPRETATION, ConversationWorkflow
from shop_voice.sessions import validate_review_hash, validate_session_id
from shop_voice.supervision import ExecutionStopped, supervise
from shop_voice.workflow import workflow_result

INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Shop Voice — Alexa+ simulated experience</title>
<style>
:root { color-scheme: dark; }
body { font-family: system-ui, sans-serif; background: #0f172a; color: #e2e8f0;
       max-width: 720px; margin: 0 auto; padding: 1.5rem; }
h1 { font-size: 1.4rem; }
.card { background: #1e293b; border: 1px solid #334155; border-radius: 10px;
        padding: 1rem; margin: 1rem 0; }
button { background: #2563eb; color: white; border: 0; border-radius: 8px;
         padding: .6rem 1.2rem; font-size: 1rem; cursor: pointer; margin-right: .5rem; }
button.secondary { background: #475569; }
button.danger { background: #b91c1c; }
button:disabled { opacity: .5; cursor: not-allowed; }
pre { background: #0b1220; padding: .8rem; border-radius: 8px; overflow-x: auto;
      font-size: .8rem; white-space: pre-wrap; }
.transcript { min-height: 4rem; }
.voice { color: #93c5fd; }
.agent { color: #86efac; }
.muted { color: #94a3b8; }
.carousel { display: flex; gap: .6rem; overflow-x: auto; padding-bottom: .4rem; }
.tile { min-width: 200px; background: #0b1220; border: 1px solid #334155;
        border-radius: 8px; padding: .7rem; }
.tile h3 { margin: 0 0 .4rem; font-size: .85rem; color: #93c5fd; }
.tile p { margin: 0; font-size: .8rem; overflow-wrap: anywhere; }
.badge { display: inline-block; background: #7c2d12; color: #fdba74; border-radius: 6px;
         padding: .1rem .5rem; font-size: .75rem; margin-right: .3rem; }
.badge.ok { background: #14532d; color: #86efac; }
</style>
</head>
<body>
<h1>Shop Voice</h1>
<p class="muted">Offline deterministic interpretation — limited caps/polos grammar, synthetic shop calendar. Draft intake is not an accepted job.</p>
<div class="card transcript" id="transcript">
  <p class="agent">Shop Voice: Tell me about the rush order.</p>
</div>
<div class="card">
  <label class="muted"><input type="checkbox" id="noise"> Machines running (input guidance only)</label>
  <label class="muted"><input type="checkbox" id="mute"> Mute voice replies</label>
  <p class="muted" id="noise-hint" hidden>Microphone capture is experimental: hold-to-talk and noisy-shop performance are not yet validated. Typed input is available; approval is always on-screen.</p>
  <button id="mic">🎤 Speak</button>
  <input id="typed" placeholder="Create an order for 20 caps by Friday" size="40">
  <button id="send">Send</button>
  <button id="retry" class="secondary">Retry / restore</button>
  <button id="new" class="secondary">New conversation</button>
  <p id="pending-status" class="muted" hidden></p>
  <button id="discard" class="secondary" hidden>Discard refused retry and edit</button>
</div>
<div class="card" id="status">
  <p class="muted">Idle. Start a request to run the workflow.</p>
</div>
<p id="receipt" class="muted" hidden></p>
<div class="card" id="proposal" hidden>
  <h2>Proposal</h2>
  <p id="current-draft"></p>
  <div class="carousel" id="proposal-cards"></div>
  <pre id="proposal-body" hidden></pre>
  <button id="approve" class="secondary">Approve</button>
  <button id="reject" class="danger">Reject</button>
</div>
<div class="card" id="audit" hidden>
  <h2>Audit trail</h2>
  <pre id="audit-body"></pre>
</div>
<script>
const $ = (id) => document.getElementById(id);
let reviewed = null;
let requestGeneration = 0;
let restoreToken = 0;
let current = null;
let busy = false;
let refusedReconciled = false;
const knownRevisions = JSON.parse(localStorage.getItem('shop-voice-revisions') || '{}');
const clientId = localStorage.getItem('shop-voice-client') || crypto.randomUUID();
localStorage.setItem('shop-voice-client', clientId);
let pendingOperation = JSON.parse(localStorage.getItem('shop-voice-pending') || 'null');
let pendingState = JSON.parse(localStorage.getItem('shop-voice-pending-state') || 'null');
const savePending = () => {
  localStorage.setItem('shop-voice-pending', JSON.stringify(pendingOperation));
  localStorage.setItem('shop-voice-pending-state', JSON.stringify(pendingState));
};
const updateControls = () => {
  for (const id of ['send', 'mic', 'retry']) $(id).disabled = busy;
  for (const id of ['approve', 'reject']) $(id).disabled = busy || !reviewed || !!pendingOperation;
  // New only detaches this view; it does not cancel any server operation.
  $('new').disabled = false;
  const refused = pendingOperation && pendingState?.status === 'refused';
  $('discard').hidden = !refused;
  $('discard').disabled = busy || !refusedReconciled;
  $('pending-status').hidden = !pendingOperation;
  $('pending-status').textContent = !pendingOperation ? '' : refused
    ? 'Message refused: ' + pendingState.error + (refusedReconciled
      ? ' Latest conversation restored. Discard the refused retry to edit in this conversation.'
      : ' Restore the latest conversation before discarding this refused retry.')
    : 'Message outcome unknown. Retry preserves the exact message and operation ID; do not edit it yet.';
};
const setBusy = (value) => {
  busy = value;
  updateControls();
};
const speak = (text) => {
  if ($('mute').checked || !('speechSynthesis' in window)) return;
  const u = new SpeechSynthesisUtterance(text);
  u.rate = 1.05;
  speechSynthesis.speak(u);
};
const say = (who, text, spoken) => {
  const p = document.createElement('p');
  p.className = who;
  p.textContent = text;
  $('transcript').appendChild(p);
  if (spoken) speak(text);
};
const post = async (path, body) => {
  const r = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
  return { body: await r.json(), status: r.status, ok: r.ok };
};
const tile = (title, lines) => {
  const d = document.createElement('div');
  d.className = 'tile';
  const h = document.createElement('h3');
  h.textContent = title;
  d.appendChild(h);
  for (const line of lines) {
    const p = document.createElement('p');
    p.textContent = line;
    d.appendChild(p);
  }
  return d;
};
const renderProposal = (p) => {
  const box = $('proposal-cards');
  box.innerHTML = '';
  box.appendChild(tile('Order', [p.target_order_id + ' — base revision ' + p.base_revision]));
  box.appendChild(tile('Blockers', p.evidence.map((b) => b.kind + ': ' + b.detail)));
  box.appendChild(tile('Schedule changes', p.schedule_changes.map((c) =>
    c.order_id + (c.source ? ' from ' + c.source.machine_id + ' on ' + c.source.day
      + ' (' + c.source.hours + 'h)' : ' (new allocation)')
      + ' → ' + c.machine_id + ' on ' + c.day + ' (' + c.hours + 'h)')));
  box.appendChild(tile('Procurement', p.procurement_actions.map((a) =>
    a.quantity + ' × ' + a.material_id)));
  box.appendChild(tile('Drafts (unsent)', p.communication_drafts.map((d) =>
    d.audience + ': ' + d.subject)));
  box.appendChild(tile('Proposal hash', [p.proposal_hash.slice(0, 12) + '…']));
  $('proposal-body').textContent = JSON.stringify(p, null, 2);
};
const renderConversation = (r) => {
  if (r.revision < (knownRevisions[r.conversation_id] ?? -1)) {
    throw new Error('Stale restore: server returned an older conversation revision. Restore again.');
  }
  knownRevisions[r.conversation_id] = r.revision;
  localStorage.setItem('shop-voice-revisions', JSON.stringify(knownRevisions));
  current = { conversation_id: r.conversation_id, revision: r.revision };
  localStorage.setItem('shop-voice-conversation', r.conversation_id);
  reviewed = null;
  $('proposal').hidden = true;
  $('status').textContent = r.interpretation + ' — ' + r.conversation.status;
  if (r.conversation.issues.length) say('agent', r.conversation.issues.join(' '));
  if (r.preview) {
    say('agent', r.preview.feasible
      ? 'Read-only feasibility preview. No order accepted. Materials may need procurement.'
      : 'Not feasible: ' + r.preview.reason);
  }
  if (r.proposal && r.conversation.status === 'awaiting_approval') {
    const draft = r.conversation.draft;
    const product = { 'CAP-EMB': 'caps', 'POLO-EMB': 'polos' }[draft.product_code] || draft.product_code;
    $('current-draft').textContent = 'Current draft for approval: ' + draft.quantity + ' ' + product
      + ' — requested deadline: ' + draft.requested_day + ' — conversation revision ' + r.revision + '.';
    renderProposal(r.proposal);
    $('proposal').hidden = false;
    reviewed = { session_id: r.session_id, proposal_hash: r.proposal.proposal_hash };
    say('agent', 'Review the exact draft plan below. Approval accepts the job; rejection retains draft intake.');
  }
};
const restore = async (generation = requestGeneration, ownsBusy = true) => {
  const id = localStorage.getItem('shop-voice-conversation');
  if (!id) return true;
  const token = ++restoreToken;
  const isLatest = () => generation === requestGeneration && token === restoreToken
    && id === localStorage.getItem('shop-voice-conversation');
  reviewed = null;
  refusedReconciled = false;
  $('proposal').hidden = true;
  if (ownsBusy) setBusy(true);
  else updateControls();
  try {
    const response = await fetch('/api/conversation?conversation_id=' + encodeURIComponent(id),
      { cache: 'no-store' });
    const r = await response.json();
    if (!isLatest()) return false;
    if (!response.ok || r.error) throw new Error(r.error || 'Conversation restore failed');
    if (r.conversation_id !== id) throw new Error('Restore returned a different conversation');
    renderConversation(r); // Only current GET views authorize proposal controls, never POST receipts.
    refusedReconciled = pendingState?.status === 'refused'
      && pendingOperation?.conversation_id === id;
  } catch (error) {
    if (!isLatest()) return false;
    reviewed = null;
    $('proposal').hidden = true;
    $('status').textContent = 'Restore failed: ' + error;
  } finally {
    if (isLatest()) {
      if (ownsBusy) setBusy(false);
      else updateControls();
    }
  }
  return isLatest();
};
const start = async (text) => {
  if (busy) return;
  if (!pendingOperation && localStorage.getItem('shop-voice-conversation')
      && current?.conversation_id !== localStorage.getItem('shop-voice-conversation')) {
    $('status').textContent = 'Restore the existing conversation before sending, or explicitly choose New conversation.';
    return;
  }
  if (pendingOperation && pendingState?.status === 'refused') {
    $('status').textContent = 'Message refused. Restore, then explicitly discard the refused retry to edit.';
    return;
  }
  if (pendingOperation && pendingOperation.text !== text) {
    $('status').textContent = 'Retry the pending message before sending different text.';
    return;
  }
  const generation = ++requestGeneration;
  reviewed = null;
  refusedReconciled = false;
  $('proposal').hidden = true;
  if (!pendingOperation) {
    pendingOperation = { text, client_id: clientId, operation_id: crypto.randomUUID(), ...(current || {}) };
    pendingState = { status: 'unknown' };
    savePending(); // Persist the exact payload BEFORE transmission; retries reuse its operation ID.
  }
  say('voice', 'You: ' + text);
  setBusy(true);
  try {
    const { body: r, status, ok } = await post('/api/start', pendingOperation);
    if (generation !== requestGeneration) return;
    if (!ok || r.error) {
      const refused = status >= 400 && status < 500 && ![408, 425, 429].includes(status);
      pendingState = { status: refused ? 'refused' : 'unknown', error: r.error || 'Request failed' };
      savePending();
      $('status').textContent = refused ? 'Message refused: ' + pendingState.error
        : 'Request outcome unknown. Retry uses the same operation ID: ' + pendingState.error;
    } else {
      // A replay receipt describes this operation's historical outcome, not the current review.
      $('receipt').hidden = false;
      $('receipt').textContent = 'Message receipt (historical, not authorization): '
        + r.conversation_id + ' revision ' + r.revision + ' — ' + r.conversation.status;
      knownRevisions[r.conversation_id] = Math.max(knownRevisions[r.conversation_id] ?? -1, r.revision);
      localStorage.setItem('shop-voice-revisions', JSON.stringify(knownRevisions));
      localStorage.setItem('shop-voice-conversation', r.conversation_id);
      pendingOperation = pendingState = null;
      savePending();
      $('status').textContent = 'Message receipt received. Restoring current conversation before review.';
    }
  } catch (error) {
    if (generation !== requestGeneration) return;
    pendingState = { status: 'unknown' };
    savePending();
    $('status').textContent = 'Request outcome unknown. Retry uses the same operation ID: ' + error;
  } finally {
    if (generation === requestGeneration) {
      const ownsView = await restore(generation, false);
      if (ownsView && generation === requestGeneration) setBusy(false);
    }
  }
};
const decide = async (decision) => {
  if (!reviewed || busy || pendingOperation) return;
  const generation = ++requestGeneration;
  setBusy(true);
  try {
    const { body: r, ok } = await post('/api/decide', { decision,
      session_id: reviewed.session_id, proposal_hash: reviewed.proposal_hash });
    if (generation !== requestGeneration) return;
    if (!ok || r.error) { $('status').textContent = r.error || 'Decision failed'; return; }
    const spoken = r.status === 'applied'
      ? 'Approved. The exact reviewed plan was applied once.'
      : 'Rejected. Schedule and procurement are unchanged; draft intake is retained, not accepted.';
    reviewed = null;
    say('agent', 'Shop Voice: ' + spoken, spoken);
    if (r.narration_warning) say('muted', r.narration_warning);
    if (r.conversation_warning) say('muted', r.conversation_warning);
    $('audit').hidden = false;
    $('audit-body').textContent = JSON.stringify(r.audit, null, 2);
  } catch (error) {
    if (generation !== requestGeneration) return;
    reviewed = null;
    $('proposal').hidden = true;
    $('status').textContent = 'Decision outcome unknown. Restore before retrying: ' + error;
  } finally {
    if (generation === requestGeneration) {
      const ownsView = await restore(generation, false);
      if (ownsView && generation === requestGeneration) setBusy(false);
    }
  }
};
$('retry').onclick = async () => {
  if (busy) return;
  if (pendingOperation && pendingState?.status !== 'refused') {
    await start(pendingOperation.text);
  } else await restore();
};
$('discard').onclick = () => {
  if (busy || !refusedReconciled || pendingState?.status !== 'refused'
      || pendingOperation?.conversation_id !== current?.conversation_id) return;
  $('typed').value = pendingOperation.text;
  pendingOperation = pendingState = null;
  refusedReconciled = false;
  savePending();
  reviewed = null;
  $('proposal').hidden = true;
  $('status').textContent = 'Refused retry discarded. Edit and send in this same conversation.';
  updateControls();
};
$('new').onclick = () => {
  ++requestGeneration;
  ++restoreToken;
  current = reviewed = pendingOperation = pendingState = null;
  refusedReconciled = false;
  savePending();
  localStorage.removeItem('shop-voice-conversation');
  $('proposal').hidden = true;
  $('receipt').hidden = true;
  $('audit').hidden = true;
  $('status').textContent = 'New conversation. Previous draft intake is retained; in-flight operations are not cancelled.';
  setBusy(false);
};
updateControls();
restore();
$('send').onclick = () => { const t = $('typed').value.trim(); if (t) start(t); };
$('typed').onkeydown = (e) => { if (e.key === 'Enter') { const t = $('typed').value.trim(); if (t) start(t); } };
$('approve').onclick = () => decide('approve');
$('reject').onclick = () => decide('reject');
$('mic').onclick = () => {
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRecognition) { say('agent', 'Shop Voice: speech is not available here; type instead.'); return; }
  const rec = new SpeechRecognition();
  rec.continuous = false;
  rec.interimResults = false;
  rec.onresult = (e) => start(e.results[0][0].transcript);
  rec.onerror = (e) => {
    if (e.error === 'not-allowed' || e.error === 'no-speech') {
      say('agent', 'Shop Voice: could not hear you. Type the order instead.');
    }
  };
  rec.start();
};
$('noise').onchange = () => {
  $('noise-hint').hidden = !$('noise').checked;
  say('agent', $('noise').checked
    ? 'Shop Voice: machines-running guidance on. Microphone capture is experimental; typed input is available.'
    : 'Shop Voice: noise mode off.');
};
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "ShopVoice/0.1"

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if urlsplit(self.path).path == "/api/conversation":
            try:
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                if set(params) != {"conversation_id"} or len(params["conversation_id"]) != 1:
                    raise ValueError("Conversation read requires only conversation_id")
                app = ConversationWorkflow(Path(self.server.runtime_dir))  # type: ignore[attr-defined]
                self._json(_conversation_view(app, app.get(params["conversation_id"][0])))
            except ValueError as error:
                self._json({"error": str(error)}, 409)
            except Exception as error:  # noqa: BLE001
                self._json({"error": str(error)}, 500)
            return
        if urlsplit(self.path).path == "/api/result":
            try:
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                if set(params) != {"session_id", "proposal_hash"} or any(
                    len(values) != 1 for values in params.values()
                ):
                    raise ValueError("Result requires only session_id and proposal_hash")
                result = workflow_result(
                    Path(self.server.runtime_dir),  # type: ignore[attr-defined]
                    session_id=params["session_id"][0],
                    proposal_hash=params["proposal_hash"][0],
                )
                self._json(result)
            except ValueError as error:
                self._json({"error": str(error)}, 409)
            return
        if self.path in ("/", "/index.html"):
            body = INDEX_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536:
                raise ValueError("JSON body must be between 1 and 65536 bytes")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise TypeError("JSON body must be an object")
        except (TypeError, ValueError, UnicodeError) as error:
            self._json({"error": str(error)}, 400)
            return
        if self.path == "/api/start":
            self._handle_start(payload)
        elif self.path == "/api/decide":
            self._handle_decide(payload)
        else:
            self._json({"error": "not found"}, 404)

    def _handle_start(self, payload: dict) -> None:
        runtime_dir = Path(self.server.runtime_dir)  # type: ignore[attr-defined]
        allowed = {"text", "client_id", "operation_id", "conversation_id", "revision"}
        if (
            not isinstance(payload, dict)
            or set(payload) - allowed
            or not isinstance(payload.get("text"), str)
            or not payload["text"].strip()
            or (("client_id" in payload) != ("operation_id" in payload))
            or (("conversation_id" in payload) != ("revision" in payload))
            or any(
                not isinstance(payload[key], str) or not payload[key].strip()
                for key in ("client_id", "operation_id", "conversation_id")
                if key in payload
            )
            or ("revision" in payload and type(payload["revision"]) is not int)
        ):
            self._json(
                {
                    "error": "Nonempty text, paired client/operation IDs and conversation/revision required"
                },
                400,
            )
            return
        try:
            completed = supervise(
                [
                    sys.executable,
                    "-m",
                    "shop_voice.prepare_cli",
                    str(runtime_dir),
                    json.dumps(payload),
                ],
                timeout=getattr(self.server, "execution_timeout", 60.0),
            )
            if completed.returncode != 0:
                error = completed.stdout.strip() or completed.stderr.strip()
                self._json({"error": error}, 409 if completed.returncode == 2 else 500)
                return
            self._json(_worker_result(completed.stdout))
        except ValueError as error:
            self._json({"error": str(error)}, 409)
        except Exception as error:  # noqa: BLE001 — retry original payload, never invent a review
            self._json({"error": str(error)}, 500)

    def _handle_decide(self, payload: dict) -> None:
        runtime_dir = Path(self.server.runtime_dir)  # type: ignore[attr-defined]
        try:
            if not isinstance(payload, dict) or set(payload) != {
                "decision",
                "session_id",
                "proposal_hash",
            }:
                raise ValueError("Decision requires only decision, session_id and proposal_hash")
            session_id = validate_session_id(payload.get("session_id"))
            proposal_hash = validate_review_hash(payload.get("proposal_hash"))
        except ValueError as error:
            self._json({"error": str(error)}, 400)
            return
        decision = payload.get("decision")
        if not isinstance(decision, str) or decision not in {"approve", "reject"}:
            self._json({"error": "decision must be approve or reject"}, 400)
            return
        try:
            # Exercise the same explicit contract in a fresh interpreter.
            try:
                completed = supervise(
                    [
                        sys.executable,
                        "-m",
                        "shop_voice.resume_cli",
                        str(runtime_dir),
                        decision,
                        "--session-id",
                        session_id,
                        "--proposal-hash",
                        proposal_hash,
                    ],
                    timeout=getattr(self.server, "execution_timeout", 60.0),
                )
                refused = completed.returncode == 1 and any(
                    line.startswith("RESUME_REFUSED: ") for line in completed.stdout.splitlines()
                )
                if completed.returncode != 0 and not refused:
                    raise ExecutionStopped(f"Execution worker exited {completed.returncode}")
                if completed.returncode == 0 and "RESULT_JSON=" not in completed.stdout:
                    raise ExecutionStopped("Execution worker exited without result")
            except ExecutionStopped as error:
                result = workflow_result(
                    runtime_dir, session_id=session_id, proposal_hash=proposal_hash
                )
                if result["decision"] != decision:
                    raise ValueError("A different decision is already committed") from error
                result["narration_warning"] = f"Decision committed; narration interrupted: {error}"
                from subprocess import CompletedProcess

                completed = CompletedProcess([], 0, "RESULT_JSON=" + json.dumps(result), "")
            if completed.returncode != 0:
                self._json({"error": completed.stdout.strip()}, 409)
                return
            result = None
            for line in completed.stdout.splitlines():
                marker = "RESULT_JSON="
                if marker in line:
                    result = json.loads(line[line.index(marker) + len(marker) :])
                    break
            if result is None:
                self._json({"error": "resume produced no result"}, 500)
                return
            store = _load_store(runtime_dir)
            audit = [
                {
                    "sequence": e.sequence,
                    "event_type": e.event_type,
                    "proposal_hash": e.proposal_hash,
                    "details": e.details,
                }
                for e in store.audit_events()
            ]
            warning = None
            try:
                app = ConversationWorkflow(runtime_dir)
                with app.coordinator._connection() as connection:
                    binding = json.loads(
                        connection.execute(
                            "SELECT binding FROM workflow_sessions WHERE session_id=?",
                            (session_id,),
                        ).fetchone()[0]
                    )
                    exists = connection.execute(
                        "SELECT 1 FROM conversations WHERE request_id=?",
                        (binding["target_order_id"],),
                    ).fetchone()
                if exists:
                    app.get(binding["target_order_id"])
            except Exception as error:  # noqa: BLE001 — mirror must not obscure committed outcome
                warning = f"Decision committed; conversation mirror pending: {error}"
            self._json({**result, "audit": audit, "conversation_warning": warning})
        except Exception as error:  # noqa: BLE001
            self._json({"error": str(error)}, 500)


def _start_operation(runtime_dir, payload):
    app = ConversationWorkflow(runtime_dir)
    client = "http:" + payload.get("client_id", uuid.uuid4().hex)
    operation = payload.get("operation_id", uuid.uuid4().hex)
    if "conversation_id" not in payload:
        previous = app.coordinator.create(
            client_id=client,
            operation_id=json.dumps(["create", operation]),
            initial_text=payload["text"],
        )
        request_id, revision = previous.conversation.request_id, previous.revision
    else:
        request_id, revision = payload["conversation_id"], payload["revision"]
    snapshot = app.coordinator.send(
        request_id,
        text=payload["text"],
        expected_revision=revision,
        client_id=client,
        operation_id=json.dumps(["send", operation]),
    )
    if (
        snapshot.conversation.status == ConversationStatus.READY_TO_PLAN
        and snapshot.conversation.draft.intent == Intent.CREATE
    ):
        snapshot = app.prepare(
            request_id,
            expected_revision=snapshot.revision,
            draft_revision=snapshot.conversation.revision,
            client_id=client,
            operation_id=json.dumps(["prepare", operation]),
        )
    return _conversation_view(app, snapshot)


def _worker_result(stdout):
    for line in stdout.splitlines():
        marker = "RESULT_JSON="
        if marker in line:
            return json.loads(line.split(marker, 1)[1])
    raise RuntimeError("Worker produced no result")


def _conversation_view(app, snapshot):
    proposal = None
    reference = snapshot.conversation.proposal
    if reference is not None and snapshot.session_id:
        plan = app.store.load_proposal(reference.proposal_hash)
        if plan is None:
            raise ValueError("Associated proposal is missing")
        proposal = asdict(plan)
        proposal["proposal_hash"] = proposal.pop("content_hash")
    return {
        **asdict(snapshot),
        "proposal": proposal,
        "conversation_id": snapshot.conversation.request_id,
        "draft_revision": snapshot.conversation.revision,
        "interpretation": INTERPRETATION,
        "order_semantics": "draft intake; accepted job only after applied approval",
    }


def _load_store(runtime_dir: Path):
    from shop_voice.store import ShopStore

    return ShopStore(runtime_dir / "shop.db")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runtime-dir",
        type=Path,
        default=os.environ.get("SHOP_VOICE_RUNTIME_DIR"),
        help="Persistent local runtime (or set SHOP_VOICE_RUNTIME_DIR); use a new directory to reset",
    )
    args = parser.parse_args()
    if args.runtime_dir is None:
        parser.error("--runtime-dir or SHOP_VOICE_RUNTIME_DIR is required; no implicit reset")
    runtime_dir = args.runtime_dir.expanduser().resolve()
    runtime_dir.mkdir(parents=True, exist_ok=True)
    port = int(os.environ.get("SHOP_VOICE_PORT", "8765"))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.runtime_dir = str(runtime_dir)  # type: ignore[attr-defined]
    print(f"Shop Voice demo on http://127.0.0.1:{server.server_port}", flush=True)
    print(f"Runtime dir: {runtime_dir}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
