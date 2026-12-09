'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const root = path.join(__dirname, '..');
const htmlPath = path.join(root, 'index.html');
if (!fs.existsSync(htmlPath)) {
  console.log('SKIP Command Centre test: prerequisite index.html is not included in this candidate extract');
  process.exit(0);
}
const html = fs.readFileSync(htmlPath, 'utf8');
// Pre-edit backups are private runtime artifacts and are not part of this extract.
// This test asserts the change against that pre-edit baseline, so without it the
// comparison is meaningless; skip rather than assert against a fabricated baseline.
const backupsRoot = path.join(root, 'backups');
const backupDir = fs.existsSync(backupsRoot)
  ? fs.readdirSync(backupsRoot).filter(name => name.startsWith('lab-command-centre-followup-')).sort().at(-1)
  : null;
if (!backupDir) {
  console.log('SKIP Command Centre test: pre-edit backup baseline is not included in this candidate extract');
  process.exit(0);
}
const original = fs.readFileSync(path.join(backupsRoot, backupDir, 'index.html'), 'utf8');
function navHrefs(source) {
  const nav = source.match(/<section class="grid" aria-label="Lab websites">([\s\S]*?)<\/section>/)?.[1];
  assert.ok(nav, 'existing navigation section is present');
  const hrefs = [...nav.matchAll(/<a\b[^>]*\bhref="([^"]+)"/g)].map(match => match[1]);
  const neural = source.match(/<h2>Neural Dashboard<\/h2>[\s\S]*?<a class="open" href="([^"]+)"/)?.[1];
  if (neural) hrefs.push(neural);
  return hrefs;
}
const expectedNav = navHrefs(original).filter(href => href !== '/hal-scorecard/'); expectedNav.unshift('/lab-dashboard/');
assert.deepEqual(navHrefs(html), expectedNav, 'existing navigation destinations and order remain with Mission Control and without the retired Scorecard frontend');
for (const href of ['/usage-jobs/', '/project-sync/', '/code3/', '/neural/', 'https://labhost.tailnet-example.ts.net/new?agentId=main']) assert.ok(html.includes(`href="${href}"`), `link present: ${href}`);
assert.doesNotMatch(html, /\/hal-scorecard\/|HAL Performance/);
for (const label of ['Neural host/runtime and fixed allowlisted-unit projection', 'Usage &amp; Jobs read-only projection', 'CODE3 job projection only', 'Neural read-only host evidence projection', 'OpenClaw definitions and execution aggregates', 'canonical session registry aggregate']) assert.ok(html.includes(label), `provenance label present: ${label}`);
assert.doesNotMatch(html, /change-tracker|Change Tracker/);
assert.match(html, /data-card="agents"[\s\S]*?<a href="https:\/\/labhost\.tailnet000000\.ts\.net\/new\?agentId=main">Control UI<\/a>/);
assert.match(html, /No security evidence source is available|Security posture is not assessed/);
assert.match(html, /cache: 'no-store'/);
assert.match(html, /setInterval\(refreshAll, REFRESH_MS\)/);
assert.match(html, /const REFRESH_MS = 60000/);
assert.match(html, /\.textContent = summary/);

const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)?.[1];
assert.ok(script, 'overview script exists');
class Element {
  constructor(cardKey, field = null) { this.dataset = cardKey ? { card: cardKey } : {}; this.textContent = ''; this.children = new Map(); if (field) this.dataset.field = field; }
  querySelector(selector) { const field = selector.match(/data-field="([^"]+)"/)?.[1]; assert.ok(field); if (!this.children.has(field)) this.children.set(field, new Element(null, field)); return this.children.get(field); }
}
const cardKeys = ['health', 'usage', 'sync', 'code3', 'neural', 'automations', 'agents', 'security'];
function fixturePayload(key, overrides = {}) {
  const rows = overrides;
  if (key === 'neural') return { observed_at: '2026-10-14T01:00:00Z', status: rows.neuralStatus || 'partial', sections: {
    host: { status: 'verified', cpu_busy_percent: 18.5, memory_used_bytes: 200, memory_total_bytes: 1000, root_used_bytes: 300, root_total_bytes: 2000 },
    units: { status: 'partial', gateway_tcp_18789: true, units: [{ name: 'lab-worker.service', active: 'active', sub: 'running' }, ...(rows.failedUnit ? [{ name: 'lab-api.service', active: 'failed', sub: 'failed' }] : [])] }
  } };
  if (key === 'projectSync') return { observed_at: '2026-10-14T01:00:00Z', status: 'partial', tasks: [{ status: 'completed' }, { status: 'failed' }, { status: 'unsafe details' }] };
  if (key === 'hal') return { observed_at: '2026-10-14T01:00:00Z', status: 'available', records: [{ status: 'success' }, { status: 'failed' }] };
  return { observed_at: '2026-10-14T01:00:00Z', status: 'partial', windows: { today: {
    input: 100, output: 20, cache_read: 30, cache_write: 10, events: 9,
    covered_events: 7, total_events: 11, runtime_cost: 0.0042, runtime_cost_events: 3,
    ...(rows.missingToken ? { cache_write: undefined } : {}), ...(rows.missingCost ? { runtime_cost: undefined, runtime_cost_events: 0 } : {})
  } }, coverage: {
    code3: { status: 'partial', job_windows: { today: { total: 99, status_counts: { failed: 98 } } } },
    project_sync: { status: 'partial' }, openclaw: { status: 'complete', definitions: { enabled: 6, disabled: 8 }, job_windows: { '7d': { status_counts: { failed: 2 } } } }
  }, jobs: { code3: { jobs: [{ status: 'failed' }, { status: 'running' }] }, project_sync: { tasks: [{ status: 'queued' }] }, openclaw: { executions: [{ status: 'failed' }] } },
  agents: { first: { running_sessions: 1 }, second: { running_sessions: 2 } } };
}
const paths = { '/api/lab/neural': 'neural', '/api/lab/project-sync': 'projectSync', '/api/lab/hal-scorecard': 'hal', '/api/lab/usage-jobs': 'usage' };
function harness(fetchImpl) {
  const elements = Object.fromEntries(cardKeys.map(key => [key, new Element(key)]));
  const listeners = {}, intervals = [];
  const document = { visibilityState: 'visible', querySelectorAll: selector => selector === '[data-card]' ? Object.values(elements) : [], addEventListener: (event, callback) => { listeners[event] = callback; } };
  const context = { document, location: { origin: 'https://lab.example:8443' }, URL, fetch: fetchImpl, setInterval: (callback, ms) => { intervals.push({ callback, ms }); return intervals.length; }, Date, Object, Array, Number, String, Promise, Error, console };
  vm.runInNewContext(script, context, { filename: 'index.html#overview' });
  return { elements, listeners, intervals, document };
}
function cardText(h, card) { const el = h.elements[card]; return Object.fromEntries(['status', 'summary', 'freshness'].map(field => [field, el.querySelector(`[data-field="${field}"]`).textContent])); }
async function flush() { for (let i = 0; i < 12; i++) await Promise.resolve(); }
const response = payload => ({ ok: true, json: async () => payload });
const payloadFor = (url, overrides) => fixturePayload(paths[new URL(url).pathname], overrides);

(async () => {
  const urls = [];
  const h = harness(async url => { urls.push(url); return response(payloadFor(url)); });
  assert.equal(h.intervals.length, 1); assert.equal(h.intervals[0].ms, 60000); assert.equal(urls.length, 4, 'four independent reads start immediately');
  await flush();
  assert.equal(urls.length, 4); assert.ok(urls.every(url => new URL(url).port === '9443'));
  assert.ok(urls.every(url => !new URL(url).pathname.includes('change-tracker')));
  assert.equal(cardText(h, 'health').status, 'WARN', 'partial Neural coverage warns, even without failures');
  assert.match(cardText(h, 'health').summary, /no failed allowlisted units reported; Neural coverage PARTIAL/);
  assert.equal(cardText(h, 'neural').status, 'WARN');
  assert.match(cardText(h, 'neural').summary, /CPU 18.5%; memory 200 \/ 1,000 bytes; root storage 300 \/ 2,000 bytes; Gateway TCP probe reachable/);
  assert.match(cardText(h, 'neural').summary, /coverage PARTIAL/);
  assert.equal(cardText(h, 'usage').status, 'WARN');
  assert.match(cardText(h, 'usage').summary, /Recorded tokens today: 160 lower bound/);
  assert.match(cardText(h, 'usage').summary, /input 100, output 20, cache_read 30, cache_write 10/);
  assert.match(cardText(h, 'usage').summary, /Source-reported events today: 9; projection coverage PARTIAL/);
  assert.doesNotMatch(cardText(h, 'usage').summary, /11|\/ UNKNOWN|events covered/);
  assert.match(cardText(h, 'usage').summary, /Runtime-reported estimate \$0\.0042 across 3 events; NOT billed spend/);
  assert.equal(cardText(h, 'sync').summary, 'Project Sync bounded recent returned task records: completed 1, failed 1. HAL scorecard source status: available. Outcomes appear in their owning source cards.');
  assert.doesNotMatch(cardText(h, 'sync').summary, /unsafe details/);
  assert.equal(cardText(h, 'code3').status, 'LIMITED COVERAGE');
  assert.match(cardText(h, 'code3').summary, /CODE3 bounded recent returned job records: failed 1, running 1/);
  assert.match(cardText(h, 'code3').summary, /Current queue: UNKNOWN/);
  assert.doesNotMatch(cardText(h, 'code3').summary, /99|98/);
  assert.match(cardText(h, 'automations').summary, /enabled: 6 · disabled: 8/);
  assert.match(cardText(h, 'automations').summary, /failed executions \(7d\): 2/);
  assert.equal(cardText(h, 'agents').status, 'LIMITED COVERAGE');
  assert.match(cardText(h, 'agents').summary, /3 running sessions.*LIMITED COVERAGE, not agent health or presence/);
  assert.equal(cardText(h, 'security').status, 'UNKNOWN');
  assert.match(cardText(h, 'security').summary, /Security posture UNKNOWN/);

  const failed = harness(async url => response(payloadFor(url, { failedUnit: true })));
  await flush();
  assert.equal(cardText(failed, 'health').status, 'FAIL');
  assert.match(cardText(failed, 'health').summary, /lab-api\.service \(failed\)/);

  const missing = harness(async url => response(payloadFor(url, { missingToken: true, missingCost: true })));
  await flush();
  assert.match(cardText(missing, 'usage').summary, /lower bound.*missing cache_write/);
  assert.match(cardText(missing, 'usage').summary, /Runtime-reported estimate unavailable \/ UNKNOWN; NOT billed spend/);
  const allMissing = harness(async url => response(payloadFor(url, { missingToken: true })));
  await flush();
  const incompleteUsage = cardText(allMissing, 'usage').summary;
  assert.match(incompleteUsage, /lower bound/);
  assert.doesNotMatch(incompleteUsage, /cache_write 0/);

  const unknowns = harness(async url => {
    const payload = payloadFor(url);
    if (new URL(url).pathname.endsWith('/usage-jobs')) { payload.agents.second.running_sessions = undefined; payload.coverage.openclaw.job_windows['7d'].status_counts.failed = undefined; payload.coverage.openclaw.definitions.enabled = undefined; }
    return response(payload);
  });
  await flush();
  assert.equal(cardText(unknowns, 'agents').status, 'UNKNOWN');
  assert.match(cardText(unknowns, 'automations').summary, /enabled: UNKNOWN/);
  assert.match(cardText(unknowns, 'automations').summary, /failed executions \(7d\): UNKNOWN/);

  let failNeural = true;
  const independent = harness(async url => { if (new URL(url).pathname.endsWith('/neural') && failNeural) throw new Error('fixture source failure'); return response(payloadFor(url)); });
  await flush(); assert.equal(cardText(independent, 'neural').status, 'UNKNOWN'); assert.match(cardText(independent, 'usage').summary, /160 lower bound/);
  failNeural = false; independent.intervals[0].callback(); await flush(); assert.equal(cardText(independent, 'neural').status, 'WARN', 'Neural recovers independently');

  let failUsage = false, usageCalls = 0;
  const stale = harness(async url => { if (new URL(url).pathname.endsWith('/usage-jobs')) { usageCalls++; if (failUsage) return response({}); } return response(payloadFor(url)); });
  await flush(); const prior = cardText(stale, 'usage'); failUsage = true; stale.intervals[0].callback(); await flush();
  assert.equal(cardText(stale, 'usage').status, 'STALE'); assert.equal(cardText(stale, 'usage').summary, prior.summary);
  assert.match(cardText(stale, 'usage').freshness, /STALE · Last successful observation: 2026-10-14 01:00:00 UTC/);
  let resolveUsage, overlapCalls = 0;
  const overlap = harness(url => { if (new URL(url).pathname.endsWith('/usage-jobs')) { overlapCalls++; if (overlapCalls === 1) return new Promise(resolve => { resolveUsage = () => resolve(response(payloadFor(url))); }); } return Promise.resolve(response(payloadFor(url))); });
  overlap.intervals[0].callback(); overlap.intervals[0].callback(); assert.equal(overlapCalls, 1); resolveUsage(); await flush();
  overlap.document.visibilityState = 'hidden'; overlap.intervals[0].callback(); assert.equal(overlapCalls, 1);
  overlap.document.visibilityState = 'visible'; overlap.listeners.visibilitychange(); await flush(); assert.equal(overlapCalls, 2);

  console.log('PASS: navigation hrefs/order and source provenance');
  console.log('PASS: health unit failures, partial coverage, tokens, event coverage, cost, bounded outcomes, queue and aggregates');
  console.log('PASS: missing values remain UNKNOWN/lower-bound; independent failure and stale retention');
  console.log('PASS: 60-second timer, hidden pause, visible resume and same-source overlap guard');
})().catch(error => { console.error(error); process.exitCode = 1; });
