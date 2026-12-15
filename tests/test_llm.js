const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

class Element {
  constructor() {
    this.children = [];
    this.dataset = {};
    this.textContent = '';
    this.scrollHeight = this.scrollTop = this.clientHeight = 0;
  }
  append(...children) {
    for (const child of children) { child.parent = this; this.children.push(child); }
  }
  remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); }
  setAttribute() {}
  addEventListener(name, handler) { this[name] = handler; }
  replaceChildren(...children) { this.children = children; }
  add(option) { this.children.push(option); }
  get childElementCount() { return this.children.length; }
  get firstElementChild() { return this.children[0]; }
  get firstChild() { return this.children[0]; }
  get lastChild() { return this.children.at(-1); }
}

async function render(events, state = {}, overrides = {}) {
  const elements = new Map();
  const document = {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, new Element());
      return elements.get(id);
    },
    createElement: () => new Element(),
  };
  const errors = [];
  document.getElementById('mic-reference').parentElement = new Element();
  const scripts = ['status.js', 'llm.js'].map(file =>
    fs.readFileSync(path.join(__dirname, '../src/utilities/ui', file), 'utf8'));
  vm.runInNewContext(scripts.join('\n'), {
    document, Date, AbortSignal, stopping: false, sessionStopped: true,
    setStatusChip() {},
    writeOutput: (...args) => errors.push(args),
    fetch: async () => ({ok: true, json: async () => ({enabled: true, phase: 'listening', events, sequence: events.length, ...state})}),
    ...overrides,
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(errors, []);
  return {output: elements.get('llm-output'), trigger: elements.get('llm-trigger'), elements};
}

test('microphone panel resolves profile names with the configured host API', async () => {
  const {elements} = await render([], {}, {
    sessionStopped: false, setTimeout() {},
    Option: class { constructor(text, value) { Object.assign(this, {text, value}); } },
    fetch: async url => {
      const devices = ['MME', 'Windows WASAPI'].flatMap((host, i) =>
        ['BY-V4', 'Realtek(R) Audio'].map((name, j) => ({id: 2 * i + j, name: 'Microphone (' + name + ')', host})));
      return {ok: true, json: async () => url.endsWith('/microphones') ? {devices} :
        {enabled: false, phase: 'ready', microphones: {version: 0, primary: 'BY-V4 Windows WASAPI',
          reference: 'Realtek(R) Audio Windows WASAPI', dual: true, status: 'Dual mic', primary_silent: true}}};
    },
  });
  assert.match(elements.get('mic-status').textContent, /No primary signal/);
  assert.equal(elements.get('mic-status').dataset.warning, 'true');
  assert.equal(elements.get('mic-primary').value, '2');
  assert.equal(elements.get('mic-reference').value, '3');
  assert.equal(elements.get('mic-mode').value, 'dual');
});

test('microphone panel applies two distinct host inputs without changing LISTEN', async () => {
  const posts = [];
  const {elements} = await render([], {}, {
    sessionStopped: false, setTimeout() {},
    Option: class { constructor(text, value) { Object.assign(this, {text, value}); } },
    fetch: async (url, options) => {
      if (options.method === 'POST') posts.push([url, JSON.parse(options.body)]);
      const devices = [0, 1].map(id => ({id, name: 'Input ' + id, host: 'Test'}));
      return {ok: true, json: async () => url.endsWith('/microphones') ? {devices} :
        {enabled: true, phase: 'listening', microphones: {version: 0, primary: 0, dual: false, status: 'Single mic'}}};
    },
  });
  const mic = elements.get('mic-controls'), ref = elements.get('mic-reference');
  assert.equal(ref.parentElement.hidden, true);
  elements.get('mic-mode').value = 'dual';
  ref.value = '0';
  mic.change();
  assert.equal(ref.parentElement.hidden, false);
  assert.equal(elements.get('mic-apply').disabled, true);
  ref.value = '1';
  mic.change();
  assert.equal(elements.get('mic-apply').disabled, false);
  await elements.get('mic-apply').click();
  assert.deepEqual(posts, [['/api/llm/microphones', {primary: 0, reference: 1, dual: true}]]);
});

for (const [stopPath, label] of [['audio', 'Audio'], ['text', 'Text'], ['llm', 'LLM']]) {
  test(`${label} Stop is visible before any transcript`, async () => {
    const {output} = await render([
      {type: 'command.fast_stop', stop_path: stopPath, stream_id: 1, segment_id: -1,
        slots: {I: 'stop', T: 'none', P: 'none'}},
      {type: 'command.dispatch', stop_path: stopPath, stream_id: 1, segment_id: -1, task_id: 0, result: {ok: true}},
    ]);
    assert.equal(output.childElementCount, 1);
    assert.equal(output.firstChild.firstChild.textContent, 'Stop');
    assert.equal(output.firstChild.lastChild.textContent, `${label} STOP · Task 0 requested · Task 0 accepted`);
  });
}

test('late transcript and LLM output preserve the accepted Stop display', async () => {
  const {output} = await render([
    {type: 'command.fast_stop', stop_path: 'audio', stream_id: 1, segment_id: 0},
    {type: 'transcript.final', text: '停', stream_id: 1, segment_id: 0},
    {type: 'command.final', slots: {I: 'zoom in'}, status: 'EXECUTE', stream_id: 1, segment_id: 0},
  ]);
  assert.equal(output.childElementCount, 2);
  assert.equal(output.firstChild.firstChild.textContent, 'Stop');
  assert.equal(output.firstChild.lastChild.textContent, 'Audio STOP · Task 0 requested');
});

test('audio detection with LISTEN off is labeled without claiming a task trigger', async () => {
  const {output, trigger} = await render([
    {type: 'command.final', source: 'acoustic_stop', stream_id: 1, segment_id: -1,
      status: 'EXECUTE', slots: {I: 'stop'}},
    {type: 'command.stop_detected', stop_path: 'audio', stop_id: 1, stream_id: 1, segment_id: -1},
    {type: 'command.suppressed', stop_path: 'audio', stop_id: 1, stream_id: 1, segment_id: -1,
      message: 'LISTEN is off.'},
  ], {enabled: false});
  assert.equal(output.childElementCount, 1);
  assert.equal(output.firstChild.lastChild.textContent, 'Audio STOP · Not triggered: LISTEN is off.');
  assert.equal(output.firstChild.dataset.command, 'false');
  assert.equal(trigger.textContent, 'Last voice trigger: none');
});

test('distinct audio detections sharing an ASR segment retain their own acknowledgements', async () => {
  const {output} = await render([
    {type: 'command.fast_stop', stop_path: 'audio', stop_id: 1, stream_id: 1, segment_id: -1},
    {type: 'command.fast_stop', stop_path: 'audio', stop_id: 2, stream_id: 1, segment_id: -1},
    {type: 'command.dispatch', stop_path: 'audio', stop_id: 2, stream_id: 1, segment_id: -1, result: {ok: true}},
    {type: 'command.dispatch', stop_path: 'audio', stop_id: 1, stream_id: 1, segment_id: -1, result: {ok: false, error: 'Stop unconfirmed'}},
  ]);
  assert.equal(output.childElementCount, 2);
  assert.equal(output.firstChild.lastChild.textContent, 'Audio STOP · Task 0 failed: Stop unconfirmed');
  assert.equal(output.lastChild.lastChild.textContent, 'Audio STOP · Task 0 requested · Task 0 accepted');
});

test('later text and LLM detections show their suppression and preserve the winning audio trigger', async () => {
  const {output, trigger} = await render([
    {type: 'command.fast_stop', stop_path: 'audio', stop_id: 1, stream_id: 1, segment_id: 0},
    {type: 'command.dispatch', stop_path: 'audio', stop_id: 1, stream_id: 1, segment_id: 0, result: {ok: true}},
    ...['text', 'llm'].flatMap((stop_path, i) => [
      {type: 'command.stop_detected', stop_path, stop_id: i + 2, stream_id: 1, segment_id: 0},
      {type: 'command.suppressed', stop_path, stop_id: i + 2, stream_id: 1, segment_id: 0,
        message: 'Stop already handled for this utterance.'},
    ]),
  ], {last_trigger: {path: 'audio', task_id: 0, task_name: 'Stop'}});
  assert.equal(output.childElementCount, 3);
  assert.equal(output.children[1].lastChild.textContent, 'Text STOP · Not triggered: Stop already handled for this utterance.');
  assert.equal(output.children[2].lastChild.textContent, 'LLM STOP · Not triggered: Stop already handled for this utterance.');
  assert.equal(trigger.textContent, 'Last voice trigger: Audio · Task 0 (Stop)');
});

test('last trigger survives an empty event poll and pending stops remain explicit', async () => {
  const {trigger} = await render([], {last_trigger: {path: 'text', task_id: 0, task_name: 'Stop', pending: true}});
  assert.equal(trigger.textContent, 'Last voice trigger: Text · Task 0 (Stop) · Stop acknowledgement pending');
  const {output} = await render([
    {type: 'command.dispatch', stop_path: 'llm', stop_id: 1, stream_id: 1, segment_id: 0, result: {ok: true, pending: true}},
  ]);
  assert.equal(output.firstChild.lastChild.textContent, 'LLM STOP · Task 0 requested · Stop acknowledgement pending');
});

test('remote Reset is queued as Scrub Nurse task 1, never local forward', async () => {
  const remote = {task_id: 1, remote: true};
  const {trigger, output} = await render([
    {type: 'transcript.final', segment_id: 1, text: 'Reset scrub nurse.'},
    {type: 'command.final', segment_id: 1, status: 'EXECUTE', slots: {I: 'reset', T: 'scrub nurse'}},
    {type: 'command.dispatch', segment_id: 1, ...remote, result: {ok: true}},
  ], {last_trigger: {path: 'llm', ...remote}});
  assert.equal(trigger.textContent, 'Last voice trigger: LLM · Scrub Nurse Task 1');
  assert.match(output.firstChild.lastChild.textContent, /Scrub Nurse Task 1 queued/);
});

test('the voice panel uses the same Reset index as the task buttons', async () => {
  const {trigger} = await render([], {last_trigger: {path: 'llm', task_id: 12, task_name: 'Reset'}});
  assert.equal(trigger.textContent, 'Last voice trigger: LLM · Task 1 (Reset)');
});
