const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const asset = name => fs.readFileSync(path.join(__dirname, '../src/utilities/ui', name), 'utf8');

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
