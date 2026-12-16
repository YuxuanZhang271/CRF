const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const statusScript = fs.readFileSync(path.join(__dirname, '../src/utilities/ui/status.js'), 'utf8');

function panel() {
  const ui = path.join(__dirname, '../src/utilities/ui');
  const html = fs.readFileSync(path.join(ui, 'index.html'), 'utf8');
  const js = fs.readFileSync(path.join(ui, 'dashboard.js'), 'utf8');
  const elements = {};
  function getElementById(id) {
    assert.ok(html.includes('id="' + id + '"'));
    return elements[id] ??= {dataset: {}, addEventListener() {}, querySelector() { return this; }};
  }
  const buttons = {};
  for (const [, index, label] of html.matchAll(/data-scrub="(\d+)"[^>]*><span>\d+<\/span> (\w+)<\/button>/g)) {
    buttons[label] = {dataset: {scrub: index}, setAttribute() {}, addEventListener(name, fn) { this[name] = fn; }};
  }
  const sent = [];
  const document = {getElementById, querySelectorAll: selector => selector === '[data-scrub]' ? Object.values(buttons) : []};
  const context = vm.createContext({document, manualControlsLocked: () => false, AbortSignal,
    freedriveBusy: false, freedrivePending: false, fetch: async (url, options) => {
      assert.equal(url, '/api/scrub-nurse/task');
      sent.push(JSON.parse(options.body));
      return {ok: true, json: async () => ({ok: true})};
    }});
  vm.runInContext(statusScript, context);
  // Run the dashboard's remote controls without starting its camera or HTTP polling.
  vm.runInContext(js.slice(js.indexOf('const scrubTool ='), js.indexOf('function manualControlsLocked()')), context);
  return {render: context.renderScrub, elements, buttons, sent};
}

test('stream diagnostics display the endpoint and clear failures after reconnection', async () => {
  const js = fs.readFileSync(path.join(__dirname, '../src/utilities/ui/dashboard.js'), 'utf8');
  const elements = {};
  const document = {getElementById: id => elements[id] ??= {
    open: true, removeAttribute() {}, dataset: {}, querySelector() { return this; }
  }};
  const snapshot = {channels: {rgb: 'Disconnected'}, endpoint: {host: '127.0.0.1', port: 8765},
    errors: {rgb: 'Connection timed out'}};
  const context = vm.createContext({document, sessionStopped: true, AbortSignal, renderScrubTelemetry() {}, renderScrubBoxes() {},
    fetch: async () => ({ok: true, json: async () => snapshot})});
  vm.runInContext(statusScript, context);
  vm.runInContext(js.slice(js.indexOf('let streamSamples'), js.indexOf('function renderScrubTelemetry')), context);
  await context.pollStreams();
  assert.match(elements['sn-stream-metrics'].textContent, /127\.0\.0\.1 · TCP 8765/);
  assert.equal(elements['sn-rgb-status'].textContent, 'Connection timed out');
  assert.equal(elements['socket-status'].textContent, 'Retrying');
  assert.match(elements['socket-status'].title, /Connection timed out/);
  snapshot.errors = {};
  snapshot.channels.rgb = 'Connected';
  await context.pollStreams();
  assert.doesNotMatch(elements['sn-stream-metrics'].textContent, /timed out/);
  assert.equal(elements['sn-rgb-status'].textContent, 'Waiting for frames');
  assert.equal(elements['socket-status'].textContent, 'Connected');
  assert.doesNotMatch(elements['socket-status'].title, /timed out/);
  snapshot.frames = {rgb: {timestampNs: '123', simulated: true}};
  snapshot.imageStats = {rgb: {received: 8, gaps: 2, rejected: 1}};
  elements['sn-rgb'].complete = true;
  context.performance = performance;
  await context.pollStreams();
  assert.match(elements['sn-stream-summary'].textContent, /SIM/);
  assert.match(elements['sn-stream-metrics'].textContent, /8 received .*2 missing .*1 rejected/);
  assert.equal(elements['sn-rgb'].src, '/api/scrub-nurse/rgb?stamp=123');
  elements['sn-rgb'].onload();
  assert.equal(elements['sn-rgb'].hidden, false);
  snapshot.frames = {};
  await context.pollStreams();
  assert.equal(elements['sn-rgb'].hidden, true);
});

test('Socket distinguishes discovery, partial connections, disabled streaming and failed polling', () => {
  const {socketStatus} = vm.runInNewContext(statusScript + '\n({socketStatus})');
  assert.equal(socketStatus(null).label, 'Unavailable');
  assert.equal(socketStatus({channels: {}}).label, 'Disabled');
  assert.equal(socketStatus({channels: {rgb: 'Token required'}}).label, 'Token required');
  const channels = {rgb: 'Discovering', depth: 'Discovering'};
  assert.equal(socketStatus({channels}).label, 'Discovering');
  assert.equal(socketStatus({channels}).tone, 'warning');
  assert.equal(socketStatus({channels, endpoint: {host: '127.0.0.1'}}).label, 'Connecting');
  const partial = socketStatus({channels: {robot: 'Connected', perception: 'Connected',
    system: 'Connected', rgb: 'Connected', depth: 'Disconnected'}});
  assert.equal(partial.label, 'Partial 4/5');
  assert.equal(partial.tone, 'warning');
  assert.match(partial.title, /depth · Disconnected/);
});

test('dashboard Give submits task 18 alone or after Grab and displays the controller decision', async () => {
  for (const afterGrab of [false, true]) {
    const {render, elements, buttons, sent} = panel();
    const target = 'needle_holder';
    elements['scrub-tool'].value = target;
    const online = {connection: 'Online', revision: 'start'};
    render(online);
    if (afterGrab) {
      await buttons.Grab.click();
      assert.deepEqual(sent[0], {index: 17, target, revision: 'start'});
      render({...online, revision: 'next', task: {index: 17, target, state: 'SUCCEEDED'}});
    }
    await buttons.Give.click();
    assert.deepEqual(sent.at(-1), {index: 18, target, revision: afterGrab ? 'next' : 'start'});
    const task = {index: 18, target, state: 'RUNNING', step: 1};
    render({...online, task});
    const result = elements['scrub-result'];
    assert.match(result.textContent, /18 .*Check or grab/);
    render({...online, task: {...task, step: 2, grip_confirmation: afterGrab ? 'HELD_RECORD' : 'ACTUATOR_ACK'}});
    assert.match(result.textContent, /Deliver 2\/2/);
    assert.equal(result.textContent.includes('Grab skipped'), afterGrab);
    render({...online, task: {...task, state: 'REJECTED', code: 'PRECONDITION_FAILED', held_target: 'clip'}});
    assert.match(result.textContent, /Holding clip/);
  }
});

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
  render({...state, stop: {state: 'RUNNING', code: 'RELEASING'}});
  assert.match(elements['scrub-stop'].textContent, /unconfirmed.*release/);
  render({...state, stop: {state: 'SUCCEEDED'}});
  assert.match(elements['scrub-stop'].textContent, /acknowledged/);
  assert.equal(elements['scrub-tool'].disabled, true);
  render(state);
  assert.equal(elements['scrub-stop'].hidden, true);
});

test('live telemetry updates existing panels and stale or missing feedback clears coordinates', () => {
  const {render, elements} = panel();
  const arm = {data: {source: {sourceSequence: 8}}, age_s: .01, gaps: 2, body: {
    status: 'OK', positionRad: [1,2,3,4,5,6], velocityRadS: [0,0,0,0,0,null],
    tcp: {frameId: 'world', positionM: [1,2,3]}}};
  const hand = {age_s: .2, body: {visible: true, phase: 'TRACKING', pose: {positionM: [1,2,3]}}};
  const telemetry = {'robot.state': arm, 'perception.hand': hand,
    'robot.gripper': {age_s: 8, body: {command: 'GRASP', state: 'ACTUATOR_ACK'}},
    'perception.instrument': {age_s: 2, data: {frameId: 'camera'}, body: {status: 'OK', counts: {clip: 2}}}};
  render({connection: 'Waiting', telemetry});
  const value = id => elements['sn-' + id].textContent;
  assert.equal(elements['scrub-tool'].disabled, true);
  assert.equal(value('pos-5'), '6.000 rad');
  assert.equal(value('vel-5'), '—');
  assert.equal(value('gaps'), '8 / 2');
  assert.equal(value('tools'), 'clip × 2');
  assert.equal(value('ack'), 'ACTUATOR_ACK');
  assert.match(value('tcp'), /world/);
  assert.equal(value('pose'), '1.000, 2.000, 3.000 m');
  arm.stale = hand.stale = true;
  render({connection: 'Online', telemetry});
  assert.equal(value('feedback'), 'STALE');
  for (const id of ['tcp', 'pos-5', 'pose', 'phase']) assert.equal(value(id), '—');
  render(null);
  assert.equal(value('feedback'), 'No telemetry');
  assert.equal(value('tools'), '—');
  assert.equal(value('ack'), '—');
});

test('both standalone launchers serve the same controls and telemetry filters', () => {
  const paths = ['utilities/mqtt_broker/standalone', 'scrub_nurse_robo/ros2_ws/mqtt_broker'];
  for (const file of ['console.js', 'index.html', 'styles.css']) {
    const [a, b] = paths.map(dir => fs.readFileSync(path.join(__dirname, '../src', dir, 'web', file),
      'utf8').replaceAll('\r\n', '\n'));
    assert.equal(a, b);
    if (file === 'index.html') assert.match(a, /option value="telemetry"/);
  }
});

test('standalone Give targets the instrument and STOP always addresses scrub-nurse', async () => {
  const web = path.join(__dirname, '../src/utilities/mqtt_broker/standalone/web');
  const html = fs.readFileSync(path.join(web, 'index.html'), 'utf8');
  const js = fs.readFileSync(path.join(web, 'console.js'), 'utf8');
  const elements = {};
  function getElementById(id) {
    assert.ok(html.includes('id="' + id + '"'), id);
    return elements[id] ??= {value: '', classList: {toggle() {}}, addEventListener() {}};
  }
  const sent = [];
  let now = 0;
  const context = vm.createContext({document: {getElementById, querySelectorAll: () => []},
    performance: {now: () => now}, fetch: async (url, options) => {
      const command = JSON.parse(options.body);
      sent.push(command);
      return {ok: true, json: async () => ({status: 'PENDING', packet: {Device: command.device,
        body: {action: command.action === 'give' ? 'grasp' : command.action, target: command.target},
        sequenceId: sent.length, data: {requestId: 'id' + sent.length}}})};
    }});
  vm.runInContext(js.slice(0, js.indexOf('fetch("/api/options")')), context);
  const event = {preventDefault() {}};
  elements.device.value = 'scrub-nurse';
  elements.action.value = 'give';
  context.showConnection(true, 'Online');
  context.updateFields();
  assert.equal(elements['target-field'].hidden, false);
  assert.equal(elements.send.disabled, true);
  elements.target.value = 'forceps';
  context.updateFields();
  await context.submitCommand(event);
  assert.deepEqual(sent[0], {device: 'scrub-nurse', action: 'give', target: 'forceps'});
  context.renderData({chain: {grasp: 'id1', current: 'new', sequence: 5, step: 'deliver',
    active: true, target: 'forceps', message: 'delivering'}, samples: {
    'perception.instrument': {time: 100, transport: 'MQTT', body: {status: 'OK', counts: {clip: 2}}}}});
  assert.match(elements['instrument-state'].textContent, /clip × 2.*MQTT/);
  assert.equal(elements['latest-id'].textContent, 'new');
  assert.equal(elements.send.disabled, true);
  elements.device.value = 'arm-02';
  await context.submitCommand(event, true);
  assert.deepEqual(sent[1], {device: 'scrub-nurse', action: 'stop', target: null});
  const entry = {device: 'scrub-nurse', packetDevice: 'scrub-nurse', requestId: 'id2', action: 'stop',
    channel: 'response', type: 'Response', sequenceId: 2, eventSeq: 1, state: 'SUCCEEDED', code: 'OK'};
  elements.device.value = 'scrub-nurse';
  context.renderLatest([{...entry, state: 'RUNNING', code: 'RELEASING'}]);
  context.renderData({stopPending: true, stopStatus: 'RELEASING'});
  assert.equal(elements['stop-warning'].hidden, false);
  assert.equal(elements.send.disabled, true);
  now = 11000;
  context.renderLatest([{...entry, eventSeq: 2, state: 'RUNNING', code: 'RELEASING'}]);
  assert.equal(elements['latest-state'].title, 'RUNNING');
  now = 12000;
  context.renderLatest([]);
  assert.equal(elements['latest-state'].title, 'UNKNOWN');
  context.renderLatest([{...entry, eventSeq: 3}]);
  assert.equal(elements['latest-state'].title, 'UNKNOWN');
  context.renderLatest([{...entry, eventSeq: 4, stopConfirmed: true}]);
  assert.equal(elements['latest-state'].title, 'SUCCEEDED');
  context.renderData({});
  assert.doesNotMatch(elements['instrument-state'].textContent, /clip/);
});
