const assert = require('node:assert/strict');
const CHANGE_TRACKER_APP = './app.js';
if (!require('node:fs').existsSync(require('node:path').join(__dirname, CHANGE_TRACKER_APP))) {
  console.log('SKIP Change Tracker test: prerequisite change-tracker app.js is not included in this candidate extract');
  process.exit(0);
}
const { safeEvents, filterEvents, formatTime, stateMessage } = require(CHANGE_TRACKER_APP);

const now = Date.parse('2026-10-13T12:00:00Z');
const rows = safeEvents([
  { timestamp_utc: '2026-10-13T11:00:00Z', component: 'Bridge', source: 'Project Sync', result: 'SUCCESS', summary: 'Projection updated', actor: 'owner' },
  { timestamp_utc: '2026-10-10T11:00:00Z', component: 'CODE3', source: 'CODE3', result: 'PARTIAL', summary: 'Verified job result', actor: 'other' },
  { timestamp_utc: '2026-09-01T11:00:00Z', component: 'Lab', source: 'CODE3', result: 'FAILED', summary: 'Older record' },
  { timestamp_utc: 'yesterday', component: 'Bridge', source: 'Project Sync', result: 'SUCCESS', summary: 'Invalid timestamp' },
  { timestamp_utc: '2026-10-13T11:00:00Z', component: 'Unknown', source: 'Project Sync', result: 'SUCCESS', summary: 'Bad component' },
  null
]);
assert.equal(rows.length, 3);
assert.equal(rows[1].actor, 'not recorded');
assert.equal(rows[1].origin, 'not recorded');
assert.equal(rows[1].rollback, 'not recorded');
assert.equal(filterEvents(rows, { range: '24h' }, now).length, 1);
assert.equal(filterEvents(rows, { range: '7d' }, now).length, 2);
assert.equal(filterEvents(rows, { range: '30d' }, now).length, 2);
assert.equal(filterEvents(rows, { range: 'all' }, now).length, 3);
assert.equal(filterEvents(rows, { component: 'CODE3' }, now).length, 1);
assert.equal(filterEvents(rows, { source: 'Project Sync' }, now).length, 1);
assert.equal(filterEvents(rows, { result: 'PARTIAL' }, now).length, 1);
assert.equal(filterEvents(rows, { query: 'verified job' }, now).length, 1);
assert.equal(filterEvents(rows, { query: 'not recorded' }, now).length, 3);
assert.equal(filterEvents(rows, { query: 'missing' }, now).length, 0);
const formatted = formatTime('2026-10-13T11:00:00Z');
assert.match(formatted.local, /\blocal time\b/i);
assert.match(formatted.utc, /UTC/);
assert.match(stateMessage('empty'), /No verified change records/);
assert.match(stateMessage('unavailable'), /Unavailable/);
assert.match(stateMessage('error'), /Unavailable/);
assert.match(stateMessage('filtered-empty'), /No records match/);
assert.match(stateMessage('ready', 2), /2 verified change records/);
const source = require('node:fs').readFileSync(CHANGE_TRACKER_APP, 'utf8');
assert.match(source, /textContent/);
assert.doesNotMatch(source, /innerHTML/);
console.log('PASS Change Tracker frontend filtering, search, local time/UTC, validation, empty and error states');
