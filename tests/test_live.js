const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const asset = name => fs.readFileSync(path.join(__dirname, '../src/utilities/ui', name), 'utf8');

test('live and dashboard footers match with Socket after COMM', () => {
  const footer = name => asset(name).match(/<footer[^>]*>[\s\S]*?<\/footer>/)[0];
  assert.equal(footer('live.html'), footer('index.html'));
  assert.match(footer('live.html'), /id="comm-status"[\s\S]*id="socket-status"/);
});

test('live overlay toggles masks and boxes locally across polling and mode changes', async () => {
  const nodes = new Map();
  function getElementById(id) {
    if (!nodes.has(id)) nodes.set(id, {
      dataset: {}, parentElement: {}, style: {},
      addEventListener(name, callback) { this[name] = callback; },
      getAttribute(name) { return this[name]; },
      setAttribute(name, value) { this[name] = value; },
      removeAttribute(name) { delete this[name]; },
      querySelector() { return this; }
    });
    return nodes.get(id);
  }
  let poll, pollSystem;
  const state = {revision: 1, mode: 'full', scope_enabled: true, ready: true, zoom: 1.5, vision_status: 'ready'};
  const streams = {channels: {rgb: 'Connected', depth: 'Connected'}, telemetry: {}};
  const requests = [];
  const context = {
    document: {getElementById}, window: {addEventListener() {}},
    renderCameraCorrection() {}, renderSurgicalStage() {},
    AbortController, AbortSignal,
    setTimeout(callback) {
      if (callback.name === 'poll') poll = callback;
      if (callback.name === 'pollSystem') pollSystem = callback;
    },
    fetch: async (url, options) => {
      requests.push(options.method || 'GET');
      if (url === '/api/state') return {ok: true, json: async () => ({scrub_nurse: {connection: 'Online'}})};
      if (url === '/api/scrub-nurse/streams') return {ok: true, json: async () => streams};
      return {ok: true, json: async () => url === '/api/camera/state' ? {...state} : {}};
    }
  };
  vm.runInNewContext(asset('status.js') + '\n' + asset('live.js'), context);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(getElementById('scope-status').textContent, 'Ready');
  assert.equal(getElementById('socket-status').textContent, 'Connected');
  assert.equal(getElementById('comm-status').textContent, 'Online');
  assert.equal(getElementById('scrub-arm').textContent, 'Unknown');
  streams.telemetry['robot.state'] = {body: {status: 'OK'}, stale: true};
  streams.channels.depth = 'Disconnected';
  await pollSystem();
  assert.equal(getElementById('socket-status').textContent, 'Partial 1/2');
  assert.equal(getElementById('scrub-arm').textContent, 'STALE');
  assert.equal(getElementById('comm-status').textContent, 'Online');
  const toggle = getElementById('semseg-toggle'), feed = getElementById('camera-feed');
  assert.equal(toggle.textContent, 'SEMSEG');
  assert.equal(toggle['aria-pressed'], 'true');
  assert.equal(feed.src, '/api/camera/stream?revision=1');
  toggle.click();
  assert.equal(feed.src, '/api/camera/stream?revision=1&semseg=0');
  await poll();
  assert.equal(toggle['aria-pressed'], 'false');
  assert.equal(feed.style.transform, 'scale(1.5)');

  state.revision++;
  state.mode = 'test';
  await poll();
  assert.equal(toggle.textContent, 'BOXES');
  assert.equal(toggle.disabled, false);
  assert.equal(toggle['aria-pressed'], 'false');
  assert.equal(feed.src, '/api/camera/stream?revision=2&semseg=0');
  assert.equal(getElementById('perception-mode-label').textContent, 'Test · boxes off');
  toggle.click();
  await poll();
  assert.equal(toggle['aria-pressed'], 'true');
  assert.equal(feed.src, '/api/camera/stream?revision=2');
  assert.equal(getElementById('perception-mode-label').textContent, 'Test · boxes');
  toggle.click();
  assert.equal(feed.src, '/api/camera/stream?revision=2&semseg=0');
  state.ready = false;
  await poll();
  assert.equal(toggle.disabled, true);
  assert.equal(feed.src, undefined);
  state.ready = true;
  state.revision++;
  state.mode = 'full';
  await poll();
  assert.equal(toggle.textContent, 'SEMSEG');
  assert.equal(toggle.disabled, false);
  assert.equal(feed.src, '/api/camera/stream?revision=3&semseg=0');
  toggle.click();
  assert.equal(feed.src, '/api/camera/stream?revision=3');
  state.scope_enabled = false;
  await poll();
  assert.equal(getElementById('scope-status').textContent, 'Disabled');
  assert.equal(toggle.disabled, true);
  assert.equal(toggle['aria-pressed'], 'false');
  assert.ok(requests.every(method => method === 'GET'));
});
