const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const nodes = {};
const document = {getElementById(id) {
  return nodes[id] ??= {dataset: {}, complete: true, removeAttribute(key) { delete this[key]; }};
}};
let next, snapshot;
const live = {
  channels: {rgb: 'Connected', depth: 'Connected'},
  frames: {rgb: {timestampNs: '123', simulated: true}, depth: {timestampNs: '124', aligned: false}}
};
snapshot = live;
vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../src/utilities/ui/scrub_stream.js'), 'utf8'), {
  document, window: {addEventListener() {}}, setTimeout(fn) { next = fn; }, AbortSignal,
  async fetch(url) {
    assert.equal(url, '/api/scrub-nurse/streams');
    return {ok: true, json: async () => snapshot};
  }
});
setImmediate(async () => {
  assert.equal(nodes['sn-state'].textContent, 'SIM · 2/2 streams');
  assert.equal(nodes['sn-depth-label'].textContent, 'Native depth');
  assert.equal(nodes['sn-rgb'].src, '/api/scrub-nurse/rgb?stamp=123');
  nodes['sn-rgb'].onload();
  assert.equal(nodes['sn-rgb'].hidden, false);
  snapshot = {channels: live.channels};
  await next();
  assert.equal(nodes['sn-rgb'].hidden, true);
  assert.equal(nodes['sn-rgb-status'].textContent, 'No recent frame');
  snapshot = {channels: {}};
  await next();
  assert.equal(nodes['sn-state'].textContent, 'Disabled');
});
