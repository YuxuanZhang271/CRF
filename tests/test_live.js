const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('SemSeg changes only the Full-mode stream and survives polling and mode changes', async () => {
  const nodes = new Map();
  function getElementById(id) {
    if (!nodes.has(id)) nodes.set(id, {
      dataset: {}, parentElement: {}, style: {},
      addEventListener(name, callback) { this[name] = callback; },
      getAttribute(name) { return this[name]; },
      removeAttribute(name) { delete this[name]; },
      querySelector() { return {}; }
    });
    return nodes.get(id);
  }
  let poll;
  const state = {revision: 1, mode: 'full', scope_enabled: true, ready: true, zoom: 1.5};
  const requests = [];
  const context = {
    document: {getElementById}, window: {addEventListener() {}},
    renderCameraCorrection() {}, renderSurgicalStage() {},
    systemStatus: () => ({}), taskStatus: () => ({}), speechStatus: () => ({}),
    AbortController, AbortSignal,
    setTimeout(callback) { if (callback.name === 'poll') poll = callback; },
    fetch: async (url, options) => {
      requests.push(options.method || 'GET');
      return {ok: true, json: async () => url === '/api/camera/state' ? {...state} : {}};
    }
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../src/utilities/ui/live.js'), 'utf8'), context);
  await new Promise(resolve => setImmediate(resolve));
  const toggle = getElementById('semseg-toggle'), feed = getElementById('camera-feed');
  assert.equal(toggle.checked, true);
  assert.equal(feed.src, '/api/camera/stream?revision=1');
  toggle.checked = false;
  toggle.change();
  assert.equal(feed.src, '/api/camera/stream?revision=1&semseg=0');
  await poll();
  assert.equal(toggle.checked, false);
  assert.equal(feed.style.transform, 'scale(1.5)');

  state.revision++;
  state.mode = 'test';
  await poll();
  assert.equal(toggle.disabled, true);
  assert.equal(feed.src, '/api/camera/stream?revision=2');
  state.revision++;
  state.mode = 'full';
  await poll();
  assert.equal(toggle.disabled, false);
  assert.equal(feed.src, '/api/camera/stream?revision=3&semseg=0');
  toggle.checked = true;
  toggle.change();
  assert.equal(feed.src, '/api/camera/stream?revision=3');
  state.scope_enabled = false;
  await poll();
  assert.equal(toggle.disabled, true);
  assert.equal(toggle.checked, false);
  assert.ok(requests.every(method => method === 'GET'));
});
