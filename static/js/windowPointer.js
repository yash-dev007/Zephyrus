export const controls = 'button, input, select, textarea, label, a, [contenteditable]:not([contenteditable="false"]), [role="button"], [role="slider"]';

let busy = false;

// Capture on the original target so a press below the threshold still clicks it.
export function trackPointer(down, target, move, finish) {
  if (busy || !down.isPrimary || down.button !== 0) return;
  const id = down.pointerId;
  try { target.setPointerCapture(id); } catch { return; }
  busy = true;
  down.preventDefault();
  down.stopPropagation();
  const listeners = new AbortController();
  const options = { signal: listeners.signal, capture: true };
  let frame = 0, latest, started = false;

  function flush() {
    frame = 0;
    move(latest.clientX, latest.clientY);
  }

  function crossedThreshold(e) {
    return Math.max(Math.abs(e.clientX - down.clientX), Math.abs(e.clientY - down.clientY)) > 4;
  }

  function update(e) {
    if (e.pointerId !== id) return;
    if (!(e.buttons & 1)) return cancel();
    if (!started && !crossedThreshold(e)) return;
    started = true;
    latest = e;
    if (!frame) frame = requestAnimationFrame(flush);
  }

  function end(e) {
    if (e.pointerId !== undefined && e.pointerId !== id) return;
    listeners.abort();
    cancelAnimationFrame(frame);
    if (target.hasPointerCapture(id)) target.releasePointerCapture(id);
    busy = false;
    const commit = e.type === 'pointerup';
    if (!started && (!commit || !crossedThreshold(e))) return;
    if (commit) {
      move(e.clientX, e.clientY);
      const swallow = click => {
        if (click.pointerId === id) {
          click.preventDefault();
          click.stopImmediatePropagation();
        }
      };
      document.addEventListener('click', swallow, { capture: true, once: true });
      setTimeout(() => document.removeEventListener('click', swallow, true), 100);
    }
    finish(commit);
  }

  function cancel() { end({ type: 'cancel' }); }
  document.addEventListener('pointermove', update, options);
  document.addEventListener('pointerup', end, options);
  document.addEventListener('pointercancel', end, options);
  document.addEventListener('lostpointercapture', end, options);
  window.addEventListener('blur', cancel, { signal: listeners.signal });
  window.addEventListener('resize', cancel, { signal: listeners.signal });
}
