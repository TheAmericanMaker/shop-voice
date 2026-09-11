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
import subprocess
import sys
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from shop_voice.sessions import validate_review_hash, validate_session_id
from shop_voice.workflow import run_workflow, workflow_result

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
.tile p { margin: 0; font-size: .8rem; }
.badge { display: inline-block; background: #7c2d12; color: #fdba74; border-radius: 6px;
         padding: .1rem .5rem; font-size: .75rem; margin-right: .3rem; }
.badge.ok { background: #14532d; color: #86efac; }
</style>
</head>
<body>
<h1>Shop Voice</h1>
<p class="muted">Alexa+ simulated experience — speak or type a rush order, then approve or reject the plan.</p>
<div class="card transcript" id="transcript">
  <p class="agent">Shop Voice: Tell me about the rush order.</p>
</div>
<div class="card">
  <label class="muted"><input type="checkbox" id="noise"> Machines running (push-to-talk + typed input)</label>
  <label class="muted"><input type="checkbox" id="mute"> Mute voice replies</label>
  <p class="muted" id="noise-hint" hidden>Hold the mic button while you speak. In a loud shop, type instead — the approval step is always on-screen.</p>
  <button id="mic">🎤 Speak</button>
  <input id="typed" placeholder="or type: 90 caps by Friday, rush" size="40">
  <button id="send">Send</button>
</div>
<div class="card" id="status">
  <p class="muted">Idle. Start a request to run the workflow.</p>
</div>
<div class="card" id="proposal" hidden>
  <h2>Proposal</h2>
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
  return r.json();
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
const start = async (text) => {
  const generation = ++requestGeneration;
  reviewed = null;
  $('proposal').hidden = true;
  say('voice', 'You: ' + text);
  $('status').innerHTML = '<p>Running the workflow…</p>';
  const r = await post('/api/start', { text });
  if (generation !== requestGeneration) return;
  if (r.error) { $('status').innerHTML = '<p class="muted">' + r.error + '</p>'; return; }
  const blockers = r.proposal.evidence.map((b) => b.kind.replace('_', ' ')).join(' and ');
  const spoken = 'I found ' + blockers + ' and cut a proposal. Review it on screen.';
  say('agent', 'Shop Voice: I found ' + blockers + ' and cut a proposal. Review it below.', spoken);
  $('proposal').hidden = false;
  renderProposal(r.proposal);
  reviewed = { session_id: r.session_id, proposal_hash: r.proposal.proposal_hash };
  $('status').innerHTML = '<p>Interrupt raised. Approve or reject the exact proposal.</p>';
};
const decide = async (decision) => {
  if (!reviewed) return;
  const generation = requestGeneration;
  const r = await post('/api/decide', { decision,
    session_id: reviewed.session_id, proposal_hash: reviewed.proposal_hash });
  if (generation !== requestGeneration) return;
  if (r.error) { $('status').innerHTML = '<p class="muted">' + r.error + '</p>'; return; }
  const spoken = r.status === 'applied'
    ? 'Approved. The exact reviewed plan was applied once.'
    : 'Rejected. Schedule and procurement are unchanged; the intake order is retained.';
  reviewed = null;
  say('agent', 'Shop Voice: ' + spoken, spoken);
  if (r.narration_warning) say('muted', r.narration_warning);
  $('status').innerHTML = '<p>Final revision: ' + r.final_state_revision
    + ' — plans applied: ' + r.plan_applied_count + '</p>';
  $('audit').hidden = false;
  $('audit-body').textContent = JSON.stringify(r.audit, null, 2);
};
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
    ? 'Shop Voice: noise mode on. Hold the mic button while you speak, or type.'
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
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/start":
            self._handle_start(payload)
        elif self.path == "/api/decide":
            self._handle_decide(payload)
        else:
            self._json({"error": "not found"}, 404)

    def _handle_start(self, payload: dict) -> None:
        runtime_dir = Path(self.server.runtime_dir)  # type: ignore[attr-defined]
        try:
            checkpoint = run_workflow(runtime_dir)
            store = _load_store(runtime_dir)
            proposal = store.load_proposal(str(checkpoint["proposal_hash"]))
            if proposal is None:
                raise RuntimeError("Interrupted proposal is not persisted")
            self._json(
                {
                    "proposal": {
                        "proposal_id": proposal.proposal_id,
                        "proposal_hash": proposal.content_hash,
                        "base_revision": proposal.base_revision,
                        "target_order_id": proposal.target_order_id,
                        "evidence": [
                            {"kind": b.kind, "detail": b.detail} for b in proposal.evidence
                        ],
                        "schedule_changes": [
                            {
                                "day": c.day,
                                "machine_id": c.machine_id,
                                "order_id": c.order_id,
                                "hours": c.hours,
                                "source": asdict(c.source) if c.source is not None else None,
                            }
                            for c in proposal.schedule_changes
                        ],
                        "procurement_actions": [
                            {"material_id": a.material_id, "quantity": a.quantity}
                            for a in proposal.procurement_actions
                        ],
                        "communication_drafts": [
                            {"audience": d.audience, "subject": d.subject, "body": d.body}
                            for d in proposal.communication_drafts
                        ],
                    },
                    "interrupt_id": checkpoint["interrupt_id"],
                    "session_id": checkpoint["session_id"],
                }
            )
        except ValueError as error:
            self._json({"error": str(error)}, 409)
        except Exception as error:  # noqa: BLE001 — the UI shows the message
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
        if decision not in {"approve", "reject"}:
            self._json({"error": "decision must be approve or reject"}, 400)
            return
        try:
            # Exercise the same explicit contract in a fresh interpreter.
            completed = subprocess.run(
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
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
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
            self._json({**result, "audit": audit})
        except Exception as error:  # noqa: BLE001
            self._json({"error": str(error)}, 500)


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
