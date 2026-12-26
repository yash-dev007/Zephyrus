import test from 'node:test';
import assert from 'node:assert/strict';
import { clamp, resizeRect } from '../../static/js/windowResize.js';
import { trackPointer } from '../../static/js/windowPointer.js';

test('drag stays visible and all eight resize grips preserve opposite edges', () => {
  assert.equal(clamp(-34, 0, 400), 0);
  assert.equal(clamp(680, 0, 400), 400);
  assert.equal(clamp(50, 0, -20), 0);
  const rect = { left: 100, top: 80, right: 600, bottom: 480 };
  for (const edges of ['n', 'ne', 'e', 'se', 's', 'sw', 'w', 'nw']) {
    for (const dx of [-900, 900]) for (const dy of [-900, 900]) {
      const { left, top, width, height } = resizeRect(rect, edges, dx, dy, 320, 200, 800, 600);
      assert.ok(left >= 0 && top >= 0 && left + width <= 800 && top + height <= 600);
      assert.ok(width >= 320 && height >= 200);
      if (!edges.includes('w')) assert.equal(left, rect.left);
      if (!edges.includes('n')) assert.equal(top, rect.top);
      if (!edges.includes('e')) assert.equal(left + width, rect.right);
      if (!edges.includes('s')) assert.equal(top + height, rect.bottom);
    }
  }
});

test('capture filters unrelated pointers, batches moves, flushes release and cancels on blur', () => {
  globalThis.document = new EventTarget();
  globalThis.window = new EventTarget();
  let frame, captured;
  globalThis.requestAnimationFrame = cb => { assert.ok(!frame); frame = cb; return 1; };
  globalThis.cancelAnimationFrame = () => { frame = null; };
  const target = {
    setPointerCapture(id) { captured = id; },
    hasPointerCapture(id) { return captured === id; },
    releasePointerCapture() { captured = null; },
  };
  const events = [];
  const pointer = (type, clientX, pointerId = 1) => Object.assign(new Event(type),
    { clientX, clientY: 20, pointerId, isPrimary: true, button: 0, buttons: 1 });
  const start = () => trackPointer(pointer('pointerdown', 10), target, x => events.push(x), ok => events.push(ok));
  start();
  document.dispatchEvent(pointer('pointermove', 14));
  document.dispatchEvent(pointer('pointerup', 50, 2));
  assert.equal(captured, 1);
  assert.ok(!frame);
  document.dispatchEvent(pointer('pointermove', 20));
  document.dispatchEvent(pointer('pointermove', 30));
  frame();
  document.dispatchEvent(pointer('pointerup', 35));
  assert.deepEqual(events, [30, 35, true]);
  assert.equal(captured, null);
  start();
  document.dispatchEvent(pointer('pointermove', 45));
  window.dispatchEvent(new Event('blur'));
  document.dispatchEvent(pointer('pointerup', 50));
  assert.equal(captured, null);
  assert.equal(frame, null);
  assert.deepEqual(events, [30, 35, true, false]);
});
