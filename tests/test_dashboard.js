const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const asset = name => fs.readFileSync(path.join(__dirname, '../src/utilities/ui', name), 'utf8');

test('dashboard phase tides show probability while connectors show elapsed progress', () => {
  const timing = {querySelector(selector) { return this[selector] ??= {}; }};
  const context = vm.createContext({document: {getElementById: () => timing}});
  vm.runInContext(asset('stage.js'), context);
  const phases = [1, 2, 3].map(id => ({id, name: 'Phase ' + id, duration_s: 100, prob: id === 2 ? .7 : .15}));
  const rail = {children: phases.map(() => ({
    style: {setProperty(key, value) { this[key] = value; }},
    setAttribute(key, value) { this[key] = value; },
    removeAttribute(key) { delete this[key]; },
    querySelector(selector) {
      return this[selector] ??= {firstElementChild: {style: {}}, toggleAttribute() {}};
    }
  }))};
  context.renderPhaseTimeline(rail, phases, [phases[1]], 25, p => `${p * 100}%`, 1250);
  assert.equal(timing['.phase-current'].textContent, 'Phase 2');
  assert.equal(timing['.phase-metrics'].textContent, '70% · 1,250 fr · 25/100 s');
  const current = rail.children[1];
  assert.equal(current['aria-current'], 'step');
  assert.equal(current['.stage-name'].textContent, 'Phase 2');
  assert.equal(current['.phase-probability'].firstElementChild.style.height, '70%');
  assert.equal(rail.children[2]['.phase-probability'].firstElementChild.style.height, '15%');
  assert.deepEqual(rail.children.map(item => item.style['--progress']), ['100%', '25%', '0%']);
  context.renderPhaseTimeline(rail, phases, [], null, String);
  assert.equal(current['.phase-probability'].firstElementChild.style.height, '0%');
  assert.equal(current['aria-current'], undefined);
  assert.equal(timing.hidden, true);
  assert.ok(rail.children.every(item => item.style['--progress'] === '0%'));
});

test('System recording timer rolls over to the next slice and hides on stop', () => {
  const js = asset('dashboard.js');
  const status = {dataset: {}, setAttribute() {}, removeAttribute() {}};
  const record = {setAttribute() {}};
  let now = 0;
  const context = vm.createContext({
    document: {getElementById: id => ({record, 'recording-status': status})[id]},
    performance: {now: () => now}, recordingPending: false, manualControlsLocked: () => false, reportStatus() {}
  });
  vm.runInContext(js.slice(js.indexOf('const recordButton ='), js.indexOf('setInterval(updateRecordingClock')), context);
  context.renderRecording({active: true, elapsed_s: 3599.5, slice_index: 11, slice_elapsed_s: 299.5, segment_seconds: 300});
  assert.equal(record.textContent, 'STOP REC');
  assert.equal(status.hidden, false);
  assert.match(status.textContent, /59:59\s+#00011/);
  now = 1000;
  context.updateRecordingClock();
  assert.match(status.textContent, /01:00:00\s+#00012/);
  context.renderRecording({active: false});
  assert.equal(status.hidden, true);
  assert.equal(record.textContent, 'RECORD');
});

test('dashboard Flex overlays and Scrub-Nurse boxes toggle independently and expire safely', () => {
  const js = asset('dashboard.js');
  const nodes = {};
  const element = () => ({
    addEventListener(name, callback) { this[name] = callback; },
    getAttribute(name) { return this[name]; },
    setAttribute(name, value) { this[name] = String(value); },
    toggleAttribute(name, value) { this[name] = value; },
    replaceChildren() { this.children = []; },
    append(...children) { this.children.push(...children); }
  });
  const document = {getElementById: id => nodes[id] ??= element(), createElementNS: element};
  const cameraImage = element();
  let expire;
  const context = vm.createContext({document, cameraImage, sessionStopped: false,
    performance: {now: () => 0}, clearTimeout() {}, setTimeout(callback) { expire = callback; }});
  vm.runInContext(js.slice(js.indexOf('const scrubOverlay ='), js.indexOf('let streamSamples')), context);
  vm.runInContext(js.slice(js.indexOf('const flexOverlay ='), js.indexOf('function renderFrameInfo')), context);
  const frame = {width: 640, height: 360, age_s: .01, pairId: '42'};
  const sample = {data: {pairId: '42', source: {kind: 'ros2'}}, age_s: .02,
    body: {status: 'OK', objects: [{target: 'forceps', confidence: .94,
      obbPx: [[10, 30], [60, 20], [65, 50], [15, 60]]}]}};
  const camera = {ready: true, revision: 1, mode: 'full'};
  context.renderFlexPreview(camera);
  context.renderScrubBoxes(frame, sample, 0);
  const boxes = nodes['sn-boxes'];
  assert.equal(boxes.viewBox, '0 0 640 360');
  assert.equal(boxes.children[0].points, '10,30 60,20 65,50 15,60');
  assert.equal(boxes.children[1].textContent, 'forceps 94%');
  nodes['sn-overlay'].click();
  assert.equal(boxes.hidden, true);
  assert.equal(cameraImage.src, '/api/camera/stream?revision=1');
  nodes['flex-overlay'].click();
  context.renderFlexPreview({...camera, mode: 'test', revision: 2});
  assert.equal(nodes['flex-overlay'].textContent, 'BOXES');
  assert.equal(cameraImage.src, '/api/camera/stream?revision=2&semseg=0');
  nodes['sn-overlay'].click();
  assert.equal(boxes.hidden, false);
  expire();
  assert.equal(boxes.children.length, 0);
  for (const bad of [{stale: true}, {age_s: .6}, {data: {...sample.data, pairId: '41'}}]) {
    context.renderScrubBoxes(frame, {...sample, ...bad}, 0);
    assert.equal(boxes.children.length, 0);
  }
  context.renderFlexPreview({...camera, scope_enabled: false});
  assert.equal(nodes['flex-overlay'].disabled, true);
  context.renderScrubBoxes(null);
  assert.equal(nodes['sn-overlay'].disabled, true);
});

test('Flex-Endo reports the local resolution independently of incoming RGB and depth', () => {
  const js = asset('dashboard.js');
  const elements = {};
  const document = {getElementById: id => elements[id] ??= {complete: true}};
  let warning;
  const context = vm.createContext({document, performance, renderScrubBoxes() {},
    reportStatus: (key, source, message) => { warning = message; }});
  vm.runInContext(js.slice(js.indexOf('const previewKeys'), js.indexOf('async function pollStreams')), context);
  vm.runInContext(js.slice(js.indexOf('function renderFrameInfo'), js.indexOf('function renderPerception')), context);
  const camera = {ready: true, configured_size: [1504, 1504], capture_size: [1504, 1504]};
  context.renderFrameInfo(camera);
  for (const [channel, width, height] of [['rgb', 1280, 720], ['depth', 640, 480]]) {
    context.streamPreview(channel, {width, height, timestampNs: 1, sequenceId: 1});
    elements['sn-' + channel].onload();
    assert.ok(elements['sn-' + channel + '-status'].textContent.startsWith(width + '×' + height));
    assert.equal(elements['frame-info'].textContent, '1504 × 1504');
    assert.equal(warning, '');
  }
  context.renderFrameInfo({...camera, capture_size: [800, 600]});
  assert.equal(elements['frame-info'].textContent, '800 × 600');
  assert.match(warning, /800 × 600.*1504 × 1504/);
  context.renderFrameInfo(camera);
  assert.equal(elements['frame-info'].title, '');
});

test('only unmodified I requests interrupt, including when a field has focus', () => {
  const clicks = [];
  let keydown;
  const document = {
    getElementById: id => ({click: () => clicks.push(id)}),
    addEventListener(type, handler) {
      assert.equal(type, 'keydown');
      keydown = handler;
    },
  };
  vm.runInNewContext(asset('keyboard.js'), {document});
  const press = (code, options) => keydown({code, preventDefault() {}, ...options});
  for (const code of ['ArrowUp', 'ArrowDown', 'ArrowRight', 'ArrowLeft', 'BracketLeft',
    'BracketRight', 'Equal', 'Minus', 'KeyW', 'KeyA', 'KeyS', 'KeyD', 'KeyR', 'KeyF']) press(code);
  for (const letter of 'BPTRML') press('Key' + letter, {altKey: true});
  press('KeyF', {altKey: true, shiftKey: true});
  for (const flag of ['repeat', 'altKey', 'metaKey', 'shiftKey', 'ctrlKey', 'isComposing']) {
    press('KeyI', {[flag]: true});
  }
  assert.deepEqual(clicks, []);
  press('KeyI', {target: {tagName: 'INPUT'}});
  assert.deepEqual(clicks, ['interrupt']);
  assert.deepEqual(asset('index.html').match(/aria-keyshortcuts="[^"]+"/g), ['aria-keyshortcuts="i"']);
});

test('jog controls retain pointer actions and remote tasks use their own indices', () => {
  const html = asset('index.html');
  assert.deepEqual(Array.from(html.matchAll(/data-scrub="(\d+)"/g), m => Number(m[1])), [1, 17, 18]);
  for (const [key, label] of [['flex_roll_minus', 'ROLL LEFT'], ['flex_roll_plus', 'ROLL RIGHT'],
    ['flex_water', 'WATER SPRAY'], ['flex_gas', 'AIR SPRAY'], ['arm_fwd', 'FWD'], ['arm_bwd', 'BWD']]) {
    assert.match(html, new RegExp('data-key="' + key + '"[^>]*>' + label + '</button>'));
  }
});
