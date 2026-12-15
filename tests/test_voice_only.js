const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('voice page loads only speech, MQTT and recording controls', async () => {
  const read = file => fs.readFileSync(path.join(__dirname, '../src/utilities/ui', file), 'utf8');
  const page = read('voice_only.html');
  const make = () => ({
    dataset: {}, setAttribute() {},
    addEventListener(name, callback) { this['on' + name] = callback; },
    replaceChildren(...rows) { this.rows = rows; },
    click() { return this.onclick(); }
  });
  const nodes = Object.fromEntries(Array.from(page.matchAll(/ id="([^"]+)"/g), m => [m[1], make()]));
  const document = {...make(), getElementById: id => nodes[id], createElement: make};
  const posts = [];
  const packet = {type: 'Response', data: {requestId: 'abc'}, body: {action: 'deliver', state: 'ACCEPTED'}};
  const context = vm.createContext({document, AbortSignal, setTimeout() {}, confirm: () => true,
    fetch: async (url, options = {}) => {
      if (options.method === 'POST') posts.push([url, JSON.parse(options.body)]);
      const state = url === '/api/voice'
        ? {mqtt: {broker: 'local', connected: true, events: [{packet}]}, recording: {active: false}}
        : {phase: 'ready', enabled: false, sequence: 0, events: []};
      return {ok: true, json: async () => state};
    }
  });
  for (const match of page.matchAll(/<script src="\/static\/([^"]+)"/g)) {
    vm.runInContext(read(match[1]), context);
  }
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(nodes['llm-status'].textContent, 'Ready');
  assert.match(nodes.messages.rows[0].textContent, /deliver · ACCEPTED · abc/);
  assert.equal(nodes.camera, undefined);
  document.onkeydown({code: 'KeyL', altKey: true});
  document.onkeydown({code: 'KeyR', altKey: true});
  document.onkeydown({code: 'KeyI', preventDefault() {}});
  assert.deepEqual(posts.splice(0), [['/api/cmd/interrupt', {}]]);
  await nodes.listen.click();
  await nodes.record.click();
  assert.deepEqual(posts, [['/api/llm/listen', {enabled: true}], ['/api/recording/start', {confirmed: false}]]);
});
