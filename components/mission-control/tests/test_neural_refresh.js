#!/usr/bin/env node
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const neuralIndex = new URL('./neural/index.html', 'file://' + __filename);
if (!fs.existsSync(neuralIndex)) {
  console.log('SKIP Neural refresh test: prerequisite neural/index.html is not included in this candidate extract');
  process.exit(0);
}
const html = fs.readFileSync(neuralIndex, 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const elements = {};
function element(id) {
  return elements[id] ||= { className: '', textContent: '', dataset: {} };
}

const root = element('dashboard');
let renderedHtml = '';
let sections = [];
Object.defineProperty(root, 'innerHTML', {
  get: () => renderedHtml,
  set: value => {
    renderedHtml = value;
    sections = (value.match(/class="section"/g) || []).map(() => {
      const heading = { appendChild(marker) { this.marker = marker; } };
      const section = {
        marker: null,
        querySelector(selector) {
          return selector === '.section-heading' ? heading : this.marker;
        }
      };
      heading.appendChild = marker => { section.marker = marker; };
      return section;
    });
  }
});
root.querySelectorAll = selector => selector === '.section' ? sections : [];

const data = {
  status: 'verified', observed_at: '2026-10-08T18:26:00Z', sections: {
    host: { status: 'verified', observed_at: '2026-10-08T18:25:59Z', source: 'host-source' },
    network: { status: 'partial', observed_at: '2026-10-08T18:25:58Z', source: 'network-source' },
    processes: { status: 'partial', observed_at: '2026-10-08T18:25:57Z', source: 'process-source' },
    units: { status: 'verified', observed_at: '2026-10-08T18:25:56Z', source: 'unit-source' }
  }
};
const recoveryObservedAt = new Date().toISOString();
const responses = [
  { ok: true, async json() { return data; } },
  { throw: new Error('fetch failed') },
  { ok: false },
  { ok: true, async json() { throw new Error('invalid JSON'); } },
  { ok: true, async json() { return { ...data, observed_at: recoveryObservedAt }; } },
  ...['unknown', 'error'].map(status => ({
    ok: true,
    async json() {
      return {
        ...data,
        status,
        observed_at: recoveryObservedAt,
        sections: {
          ...data.sections,
          host: { ...data.sections.host, status: 'unknown' },
          network: { ...data.sections.network, status: 'error' }
        }
      };
    }
  }))
];
let intervalRefresh;
const document = {
  getElementById: element,
  createElement: () => ({ className: '', textContent: '', setAttribute(name, value) { this[name] = value; } })
};
const context = {
  document,
  location: { hostname: 'example.test' },
  fetch: async () => {
    const response = responses.shift();
    if (response.throw) throw response.throw;
    return response;
  },
  Date,
  Intl,
  Number,
  Math,
  String,
  Array,
  window: { setInterval(callback, delay) { assert.equal(delay, 30000); intervalRefresh = callback; } }
};

async function settle() { await new Promise(resolve => setImmediate(resolve)); }

(async () => {
  vm.runInNewContext(script, context);
  await settle();
  assert.equal(root.dataset.loaded, 'true');
  assert.equal(sections.length, 4);
  assert.match(renderedHtml, /host-source/);
  assert.match(renderedHtml, /Observed 2026-10-08T18:25:59Z/);
  const knownHtml = renderedHtml;
  const knownObserved = element('observed').textContent;

  for (const failure of ['fetch', 'HTTP', 'JSON']) {
    await intervalRefresh();
    assert.equal(renderedHtml, knownHtml, `${failure} failure preserves rendered section content and provenance`);
    assert.equal(element('observed').textContent, knownObserved, `${failure} failure preserves last successful observation time`);
    assert.equal(sections.filter(section => section.marker?.textContent === 'STALE / ERROR').length, 4,
      `${failure} failure marks every rendered section stale`);
    assert.equal(element('overall').textContent, 'STALE / ERROR', `${failure} failure updates global status`);
  }

  await intervalRefresh();
  assert.equal(sections.filter(section => section.marker).length, 0, 'successful refresh clears all section markers');
  assert.equal(element('overall').textContent, 'VERIFIED', 'successful refresh restores fresh global status');
  assert.equal(element('observed').textContent, recoveryObservedAt);
  for (const status of ['unknown', 'error']) {
    await intervalRefresh();
    const label = status.toUpperCase();
    assert.equal(element('overall').textContent, label, `${label} overall status text`);
    assert.equal(element('overall').className, `status-pill status-${status}`, `${label} overall status class`);
    assert.match(renderedHtml, /class="status status-unknown"><span><\/span>UNKNOWN<\/span>/,
      'unknown evidence renders its label and status class');
    assert.match(renderedHtml, /class="status status-error"><span><\/span>ERROR<\/span>/,
      'error evidence renders its label and status class');
  }
  assert.equal(typeof intervalRefresh, 'function');
  console.log('PASS Neural status badges, failure presentation, and stale-to-healthy recovery');
})().catch(error => { console.error(error); process.exitCode = 1; });
