const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function setup() {
  const button = {disabled: true, attributes: {},
    setAttribute(key, value) { this.attributes[key] = value; },
    addEventListener(event, callback) { this.click = callback; }};
  const requests = [], errors = [];
  const context = {document: {getElementById: id => id === 'distortion-toggle' ? button : null},
    AbortSignal, writeOutput: (...args) => errors.push(args),
    fetch: async (url, options) => {
      requests.push([url, JSON.parse(options.body)]);
      return {ok: true, json: async () => ({revision: 2, calibration_available: true, undistort_enabled: true})};
    }};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../src/utilities/ui/distortion.js'), 'utf8'), context);
  return {button, context, requests, errors};
}

test('button handles missing calibration, tracking locks and original/corrected selection', async () => {
  const {button, context, requests, errors} = setup();
  context.renderCameraCorrection({revision: 0, calibration_available: false, calibration_error: 'Missing JSON'});
  assert.equal(button.disabled, true);
  assert.match(button.title, /Missing JSON/);
  await button.click();
  assert.equal(requests.length, 0);
  const state = {revision: 1, calibration_available: true, undistort_enabled: false};
  context.renderCameraCorrection(state, true);
  assert.equal(button.disabled, true);
  context.renderCameraCorrection(state);
  assert.equal(button.disabled, false);
  await button.click();
  assert.deepEqual(requests, [['/api/camera/undistort', {revision: 1, enabled: true}]]);
  assert.equal(button.textContent, 'CORRECTED');
  assert.equal(button.attributes['aria-pressed'], 'true');
  context.renderCameraCorrection(state); // Ignore a response from before the switch.
  assert.equal(button.textContent, 'CORRECTED');
  assert.deepEqual(errors, []);
});

test('preview-only mode allows correction, honors server locks and recovers from a conflict', async () => {
  const {button, context, requests, errors} = setup();
  const state = {revision: 3, scope_enabled: false, calibration_available: true, undistort_enabled: true};
  context.renderCameraCorrection({...state, correction_locked: true});
  await button.click();
  assert.equal(requests.length, 0);
  context.renderCameraCorrection(state);
  assert.equal(button.disabled, false);
  context.fetch = async () => ({ok: false, json: async () => ({error: 'Camera selection changed'})});
  await button.click();
  assert.equal(button.textContent, 'CORRECTED');
  assert.equal(button.disabled, false);
  assert.equal(errors[0][1], 'Camera selection changed');
  context.renderCameraCorrection({...state, revision: 4, undistort_enabled: false});
  assert.equal(button.textContent, 'ORIGINAL');
});

test('dashboard and live view load the shared control before rendering camera state', () => {
  for (const [page, script] of [['index', 'dashboard'], ['live', 'live']]) {
    const ui = path.join(__dirname, '../src/utilities/ui');
    const html = fs.readFileSync(path.join(ui, page + '.html'), 'utf8');
    const load = html.indexOf('/static/distortion.js');
    assert.ok(html.includes('id="distortion-toggle"'));
    assert.ok(load > 0 && load < html.indexOf('/static/' + script + '.js'));
    assert.match(fs.readFileSync(path.join(ui, script + '.js'), 'utf8'), /renderCameraCorrection\(/);
  }
});
