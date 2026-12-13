const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function panel() {
  const ui = path.join(__dirname, '../src/utilities/ui');
  const html = fs.readFileSync(path.join(ui, 'index.html'), 'utf8');
  const js = fs.readFileSync(path.join(ui, 'dashboard.js'), 'utf8');
  const elements = {};
  function getElementById(id) {
    assert.ok(html.includes('id="' + id + '"'));
    return elements[id] ??= {dataset: {}};
  }
  const document = {getElementById, querySelectorAll: () => []};
  const context = vm.createContext({document, manualControlsLocked: () => false,
    freedriveBusy: false, freedrivePending: false,
    setStatusChip: (id, label) => { getElementById(id).textContent = label; }});
  // Run the dashboard's remote controls without starting its camera or HTTP polling.
  vm.runInContext(js.slice(js.indexOf('const scrubTool ='), js.indexOf('async function submitScrub')), context);
  return {render: context.renderScrub, elements};
}

test('a pending STOP locks new commands without reactivating a finished action', () => {
  const {render, elements} = panel();
  const task = {index: 17, state: 'SUCCEEDED', target: 'clip'};
  render({connection: 'Online', busy: true, task_busy: false, task, stop: {state: 'ACCEPTED'}});
  assert.equal(elements['scrub-tool'].disabled, true);
  assert.equal(elements['scrub-motion'].textContent, '—');
  assert.match(elements['scrub-stop'].textContent, /unconfirmed/);
  assert.match(elements['scrub-result'].textContent, /SUCCEEDED/);
});

test('remote refusal and acknowledgement are distinct from ongoing task feedback', () => {
  const {render, elements} = panel();
  const state = {connection: 'Online', busy: true, task_busy: true, task: {index: 18, state: 'RUNNING'}};
  render({...state, stop: {state: 'REJECTED', message: 'BUSY'}});
  assert.equal(elements['scrub-stop'].dataset.level, 'error');
  assert.match(elements['scrub-stop'].textContent, /unconfirmed.*BUSY/);
  assert.equal(elements['scrub-motion'].textContent, 'RUNNING');
  render({...state, stop: {state: 'SUCCEEDED'}});
  assert.match(elements['scrub-stop'].textContent, /acknowledged/);
  assert.equal(elements['scrub-tool'].disabled, true);
  render(state);
  assert.equal(elements['scrub-stop'].hidden, true);
});
