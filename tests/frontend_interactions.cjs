// Deterministic simulated DOM/network races, executing the production embedded JS.
// These are interaction regressions, NOT rendered-browser QA.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync(0, 'utf8');
const scenario = process.argv[2];
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const tick = () => new Promise(resolve => setImmediate(resolve));
function app(saved = {}) {
  const elements = new Map();
  function element(id = '') {
    return { id, hidden: false, disabled: false, checked: false, value: '',
      textContent: '', innerHTML: '', children: [], appendChild(p) { this.children.push(p); } };
  }
  for (const match of html.matchAll(/id="([^"]+)"/g)) elements.set(match[1], element(match[1]));
  elements.get('proposal').hidden = true;
  const storage = new Map(Object.entries(saved));
  const requests = [];
  let uuid = 0;
  const context = vm.createContext({
    document: { getElementById: id => elements.get(id), createElement: () => element() },
    localStorage: { getItem: k => storage.get(k) ?? null, setItem: (k,v) => storage.set(k,String(v)),
      removeItem: k => storage.delete(k) },
    crypto: { randomUUID: () => `uuid-${++uuid}` }, window: {}, encodeURIComponent,
    fetch: (path, options = {}) => new Promise((resolve, reject) => {
      if (path === '/api/operations' && !scenario.startsWith('stop-')) {
        const reservation = JSON.parse(options.body);
        assert.ok(['/api/start', '/api/decide'].includes(reservation.path));
        assert.equal(typeof reservation.payload, 'object');
        resolve({ok: true, status: 200, json: async () => ({operation_id: `cap-${++uuid}`})});
        return;
      }
      requests.push({ path, options, reject, reply(body, status = 200) {
        resolve({ ok: status >= 200 && status < 300, status, json: async () => body });
      } });
    }),
  });
  vm.runInContext(script, context, { filename: 'INDEX_HTML.js' });
  return { elements, storage, requests, state: expr => vm.runInContext(expr, context),
    async click(id) { const e = elements.get(id); assert.ok(e, `Missing ${id} control`);
      assert.equal(e.disabled, false, `${id} must be enabled`); e.onclick(); await tick(); },
    async send(text) { elements.get('typed').value = text; await this.click('send'); },
    next(method) { const r = requests.shift(); assert.ok(r, `Expected ${method} request`);
      assert.equal(r.options.method || 'GET', method); return r; },
  };
}
function view(id, revision, status = 'awaiting_approval', hash = `hash-${revision}`) {
  return { conversation_id: id, revision, interpretation: 'Offline deterministic interpretation',
    conversation: { status, issues: [], draft: {
      product_code: 'POLO-EMB', quantity: 10, requested_day: '2026-09-08'
    } }, session_id: `session-${revision}`,
    proposal: status === 'awaiting_approval' ? { target_order_id: id, base_revision: revision,
      evidence: [], schedule_changes: [], procurement_actions: [], communication_drafts: [],
      proposal_hash: hash } : null };
}
async function restoreInitial(a, revision = 2) { a.next('GET').reply(view('A', revision)); await tick(); }
function snapshot(a) {
  return JSON.stringify({ current: a.state('current'), busy: a.state('busy'),
    reviewed: a.state('reviewed'), storage: [...a.storage],
    proposal: a.elements.get('proposal').hidden, status: a.elements.get('status').textContent });
}
async function receipt(status) {
  const a = app();
  await a.send('Create an order for 20 caps by Friday');
  const first = a.next('POST');
  const exact = first.options.body;
  first.reject(new Error('lost response')); await tick();
  assert.match(a.elements.get('status').textContent, /unknown/i);
  await a.click('retry');
  const retry = a.next('POST'); assert.equal(retry.options.body, exact);
  retry.reply(view('A', 3)); await tick();
  assert.equal(a.elements.get('proposal').hidden, true, 'Historical receipt cannot authorize review');
  assert.equal(a.elements.get('approve').disabled, true);
  const get = a.next('GET'); assert.match(get.path, /conversation_id=A$/);
  get.reply(view('A', 7, status, 'current-hash')); await tick();
  assert.equal(a.state('current.revision'), 7);
  assert.equal(a.elements.get('proposal').hidden, status !== 'awaiting_approval');
  assert.equal(a.state('reviewed && reviewed.proposal_hash'), status === 'awaiting_approval' ? 'current-hash' : null);
  assert.match(a.elements.get('receipt').textContent, /3/, 'Historical outcome stays separate');
  assert.equal(a.state('pendingOperation'), null);
  if (status === 'awaiting_approval') {
    assert.match(a.elements.get('current-draft').textContent, /10 polos/);
    assert.match(a.elements.get('current-draft').textContent, /2026-09-08/);
    await a.click('approve');
    assert.equal(JSON.parse(a.next('POST').options.body).proposal_hash, 'current-hash');
  } else assert.equal(a.elements.get('approve').disabled, true);
}
async function restoreRace(outcome) {
  const a = app({ 'shop-voice-conversation': 'A' });
  const old = a.next('GET');
  await a.click('new');
  await a.send('Create an order for 12 polos by Tuesday');
  const fresh = a.next('POST');
  const before = snapshot(a);
  if (outcome === 'network') old.reject(new Error('old network error'));
  else if (outcome === 'error') old.reply({error: 'old server error'}, 409);
  else old.reply(view('A', 4));
  await tick();
  assert.equal(snapshot(a), before, 'Obsolete restore must not mutate identity, status, proposal or busy');
  fresh.reply(view('B', 3)); await tick();
  a.next('GET').reply(view('B', 3)); await tick();
  assert.equal(a.storage.get('shop-voice-conversation'), 'B');
  assert.equal(a.state('busy'), false);
  assert.equal(a.state('current.conversation_id'), 'B');
}
async function revisionFloor() {
  const a = app({ 'shop-voice-conversation': 'A' }); await restoreInitial(a, 9);
  await a.send('Actually make that 12'); a.next('POST').reply(view('A', 3)); await tick();
  assert.equal(a.state('current.revision'), 9, 'Receipt must never lower known revision');
  a.next('GET').reply(view('A', 4)); await tick();
  assert.equal(a.state('current.revision'), 9, 'Stale GET must never lower known revision');
  assert.equal(a.state('reviewed'), null);
  assert.equal(a.elements.get('approve').disabled, true);
  assert.match(a.elements.get('status').textContent, /older|stale/i);
}
async function conflict() {
  const a = app({ 'shop-voice-conversation': 'A' }); await restoreInitial(a);
  await a.send('Actually make that 12');
  const refused = a.next('POST'); const original = refused.options.body;
  refused.reply({error: 'stale conversation revision'}, 409); await tick();
  assert.match(a.elements.get('status').textContent, /refused/i);
  assert.equal(JSON.stringify(a.state('pendingOperation')), original);
  a.next('GET').reply(view('A', 5)); await tick();
  assert.equal(a.state('current.revision'), 5);
  assert.equal(JSON.stringify(a.state('pendingOperation')), original, 'Reconcile cannot rewrite payload');
  assert.equal(a.elements.get('approve').disabled, true, 'Unresolved refused edit blocks decisions');
  await a.click('discard');
  assert.equal(a.storage.get('shop-voice-conversation'), 'A');
  assert.equal(a.state('pendingOperation'), null);
  assert.equal(a.elements.get('typed').value, 'Actually make that 12');
  await a.send('Actually make that 10');
  const correction = a.next('POST'); const payload = JSON.parse(correction.options.body);
  assert.equal(payload.conversation_id, 'A'); assert.equal(payload.revision, 5);
  assert.notEqual(payload.operation_id, JSON.parse(original).operation_id);
  correction.reply(view('A', 7)); await tick(); a.next('GET').reply(view('A', 7)); await tick();
  assert.equal(a.state('current.revision'), 7);
  assert.equal(a.elements.get('approve').disabled, false);
}
async function unknown() {
  const a = app({ 'shop-voice-conversation': 'A' }); await restoreInitial(a);
  await a.send('Actually make that 12'); const first = a.next('POST');
  first.reply({error: 'server may have committed'}, 500); await tick();
  a.next('GET').reply(view('A', 5)); await tick();
  assert.match(a.elements.get('pending-status').textContent, /unknown/i);
  assert.equal(a.elements.get('discard').hidden, true, 'Cannot discard an uncertain payload as refused');
  await a.send('Actually make that 10'); assert.equal(a.requests.length, 0);
  await a.click('retry'); assert.equal(a.next('POST').options.body, first.options.body);
}
async function latestRestore(outcome) {
  const a = app({ 'shop-voice-conversation': 'A' });
  const old = a.next('GET');
  // Exercise overlapping restore invocations with the same generation/identity.
  a.state('restore()'); const latest = a.next('GET');
  const before = snapshot(a);
  if (outcome === 'error') old.reject(new Error('obsolete restore'));
  else old.reply(view('A', 3));
  await tick(); assert.equal(snapshot(a), before, 'Latest restore token owns all UI changes');
  latest.reply(view('A', 7)); await tick();
  assert.equal(a.state('current.revision'), 7); assert.equal(a.state('busy'), false);
}
async function mismatchedRestore() {
  const a = app({ 'shop-voice-conversation': 'A' });
  a.next('GET').reply(view('B', 8)); await tick();
  assert.equal(a.storage.get('shop-voice-conversation'), 'A');
  assert.equal(a.state('reviewed'), null); assert.equal(a.state('busy'), false);
  assert.match(a.elements.get('status').textContent, /different conversation/i);
}
async function postRace(outcome) {
  const a = app(); await a.send('Create an order for 20 caps by Friday');
  const old = a.next('POST'); await a.click('new');
  await a.send('Create an order for 12 polos by Tuesday'); const fresh = a.next('POST');
  const before = snapshot(a);
  if (outcome === 'error') old.reject(new Error('obsolete send'));
  else old.reply(view('A', 3));
  await tick(); assert.equal(snapshot(a), before, 'New detaches old POST without clobbering new send');
  assert.equal(a.requests.length, 0, 'Detached POST must not launch a restore');
  fresh.reply(view('B', 3)); await tick(); a.next('GET').reply(view('B', 3)); await tick();
  assert.equal(a.state('current.conversation_id'), 'B'); assert.equal(a.state('busy'), false);
}
async function restoreFailedSend() {
  const a = app({ 'shop-voice-conversation': 'A' });
  a.next('GET').reject(new Error('offline')); await tick();
  await a.send('Actually make that 12');
  assert.equal(a.requests.length, 0, 'Restore failure must not silently create a different conversation');
  assert.equal(a.state('pendingOperation'), null);
}
async function reconcileSuperseded() {
  const a = app(); await a.send('Create an order for 20 caps by Friday');
  a.next('POST').reply(view('A', 3)); await tick(); const old = a.next('GET');
  a.state('restore()'); const latest = a.next('GET');
  const before = snapshot(a); old.reply(view('A', 3)); await tick();
  assert.equal(snapshot(a), before, 'Send finalizer cannot release newer restore busy ownership');
  latest.reply(view('A', 4)); await tick(); assert.equal(a.state('busy'), false);
}
async function launchControlRetry(mode) {
  const a = app();
  await a.send('12 caps');
  const reservation = a.next('POST');
  const exact = JSON.parse(reservation.options.body);
  reservation.reply({operation_id:'old-cap'}); await tick();
  const launch = a.next('POST');
  let stop;
  if (mode === 'prelaunch') { await a.click('stop'); stop = a.next('POST'); }
  launch.reply({error:'Unknown, used, or mismatched operation', error_kind:'operation_control'}, 409);
  await tick();
  assert.equal(a.state('pendingState.status'), 'unknown', 'Launch refusal is not durable message refusal');
  if (stop) {
    stop.reply({operation_id:'old-cap', status:'stopped', response:null}); await tick();
    assert.match(a.elements.get('stop-status').textContent, /^Stopped/);
  }
  assert.equal(JSON.stringify(a.state('pendingOperation')), JSON.stringify(exact.payload));
  assert.equal(a.elements.get('discard').hidden, true);
  await a.click('retry');
  const fresh = a.next('POST');
  assert.equal(fresh.path, '/api/operations');
  assert.equal(fresh.options.body, reservation.options.body);
  fresh.reply({operation_id:'fresh-cap'}); await tick();
  const retry = a.next('POST');
  assert.equal(retry.path, '/api/start');
  assert.equal(retry.options.headers['X-Shop-Operation'], 'fresh-cap');
  assert.equal(retry.options.body, launch.options.body);
  retry.reply(view('A', 3)); await tick();
  a.next('GET').reply(view('A', 3)); await tick();
  assert.equal(a.state('pendingOperation'), null);
  assert.equal(a.state('busy'), false);
  assert.equal(a.state('current.conversation_id'), 'A');
}
async function stopRace(mode) {
  const a = app();
  if (['completed', 'original-completed', 'wrong-cap', 'wrong-receipt'].includes(mode)) {
    a.state("reviewed = {session_id:'session', proposal_hash:'hash'}; updateControls()");
    await a.click('approve');
    const reservation = a.next('POST');
    const exact = JSON.parse(reservation.options.body);
    assert.deepEqual(exact, {path:'/api/decide', payload:{decision:'approve', session_id:'session', proposal_hash:'hash'}});
    reservation.reply({operation_id:'decision-cap'}); await tick();
    const launch = a.next('POST');
    await a.click('stop'); const stop = a.next('POST');
    const receipt = {status:'applied', decision:'approve', session_id:'session', proposal_hash:'hash',
      audit:[{sequence:7}], narration_warning:'Decision committed; narration interrupted'};
    if (mode === 'original-completed') { launch.reply(receipt); await tick(); }
    stop.reply({operation_id: mode === 'wrong-cap' ? 'other' : 'decision-cap', status:'completed',
      response:{status:200, body: mode === 'wrong-receipt' ? {...receipt, session_id:'other'} : receipt}}); await tick();
    if (mode.startsWith('wrong-')) {
      assert.match(a.elements.get('stop-status').textContent, /not confirmed/);
      assert.doesNotMatch(a.elements.get('receipt').textContent, /Exact decision receipt/); return;
    }
    assert.equal(a.elements.get('receipt').textContent, 'Exact decision receipt: ' + JSON.stringify(receipt));
    assert.match(a.elements.get('stop-status').textContent, /did not undo/);
    assert.equal(a.elements.get('audit-body').textContent, JSON.stringify(receipt.audit, null, 2));
    const before = snapshot(a); launch.reject(new Error('lost response')); await tick();
    assert.equal(snapshot(a), before); return;
  }
  assert.equal(a.elements.get('stop').disabled, true);
  await a.send('12 caps');
  const reserve = a.next('POST'); assert.equal(reserve.path, '/api/operations');
  const payload = JSON.parse(reserve.options.body).payload;
  assert.equal(JSON.stringify(payload), JSON.stringify(a.state('pendingOperation')));
  if (mode === 'reserve-new') {
    await a.click('new'); const before = snapshot(a);
    reserve.reply({operation_id: 'old'}); await tick();
    assert.equal(snapshot(a), before); assert.equal(a.requests.length, 0); return;
  }
  reserve.reply({operation_id: 'cap'}); await tick();
  const launch = a.next('POST'); assert.equal(launch.path, '/api/start');
  assert.equal(launch.options.headers['X-Shop-Operation'], 'cap');
  await a.click('stop'); const stop = a.next('POST');
  assert.equal(stop.path, '/api/stop'); assert.deepEqual(JSON.parse(stop.options.body), {operation_id:'cap'});
  if (mode === 'new') {
    await a.click('new'); await a.send('20 polos'); const before = snapshot(a);
    stop.reply({operation_id:'cap', status:'stopped', response:null}); launch.reject(new Error('old')); await tick();
    assert.equal(snapshot(a), before); return;
  }
  if (mode.startsWith('original-')) {
    launch.reply({error:'Execution cancelled'}, 500); await tick();
    if (mode === 'original-failure') stop.reject(new Error('lost'));
    else stop.reply({operation_id:'cap', status:'stopped', response:{status:500, body:{error:'Execution cancelled'}}});
    await tick();
    assert.match(a.elements.get('stop-status').textContent,
      mode === 'original-failure' ? /not confirmed/ : /^Stopped/);
    assert.equal(JSON.stringify(a.state('pendingOperation')), JSON.stringify(payload)); return;
  }
  if (mode === 'lost') {
    stop.reject(new Error('lost')); await tick();
    assert.match(a.elements.get('stop-status').textContent, /unknown|not confirmed/i);
    assert.doesNotMatch(a.elements.get('stop-status').textContent, /^Stopped/); return;
  }
  stop.reply({operation_id:'cap', status:'stopped', response:{status:500, body:{error:'interrupted'}}}); await tick();
  assert.equal(a.state('busy'), false);
  assert.equal(JSON.stringify(a.state('pendingOperation')), JSON.stringify(payload));
  assert.match(a.elements.get('stop-status').textContent, /draft|intake/i);
  await a.click('retry'); const retry = a.next('POST');
  assert.deepEqual(JSON.parse(retry.options.body).payload, payload);
  const before = snapshot(a); launch.reply(view('OLD', 3)); await tick(); assert.equal(snapshot(a), before);
}
(async () => {
  if (scenario.startsWith('stop-launch-')) await launchControlRetry(scenario.slice(12));
  else if (scenario.startsWith('stop-')) await stopRace(scenario.slice(5));
  else if (scenario.startsWith('receipt-')) await receipt(scenario.slice(8));
  else if (['restore-success', 'restore-error', 'restore-network'].includes(scenario)) await restoreRace(scenario.slice(8));
  else if (scenario === 'revision-floor') await revisionFloor();
  else if (scenario === 'conflict') await conflict();
  else if (scenario === 'unknown') await unknown();
  else if (scenario.startsWith('latest-restore-')) await latestRestore(scenario.slice(15));
  else if (scenario === 'mismatched-restore') await mismatchedRestore();
  else if (scenario.startsWith('post-race-')) await postRace(scenario.slice(10));
  else if (scenario === 'restore-failed-send') await restoreFailedSend();
  else if (scenario === 'reconcile-superseded') await reconcileSuperseded();
  else throw new Error(`Unknown scenario ${scenario}`);
  console.log(`PASS simulated DOM/network: ${scenario}`);
})().catch(error => { console.error(error); process.exitCode = 1; });
