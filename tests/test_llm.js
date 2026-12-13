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
  addEventListener() {}
  get childElementCount() { return this.children.length; }
  get firstElementChild() { return this.children[0]; }
  get firstChild() { return this.children[0]; }
  get lastChild() { return this.children.at(-1); }
}

async function render(events, state = {}) {
  const elements = new Map();
  const document = {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, new Element());
      return elements.get(id);
    },
    createElement: () => new Element(),
  };
  const errors = [];
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../src/utilities/ui/llm.js'), 'utf8'), {
    document, Date, AbortSignal, stopping: false, sessionStopped: true,
    setStatusChip() {}, speechStatus: () => ({label: 'Listening', tone: 'ready'}),
    writeOutput: (...args) => errors.push(args),
    fetch: async () => ({ok: true, json: async () => ({enabled: true, phase: 'listening', events, sequence: events.length, ...state})}),
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(errors, []);
  return {output: elements.get('llm-output'), trigger: elements.get('llm-trigger')};
}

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
