export function positionComposerPopup(popup, anchor) {
  const r = anchor.getBoundingClientRect();
  const vh = window.innerHeight || document.documentElement.clientHeight;
  const viewport = window.visualViewport;
  const vw = Math.min(document.documentElement.clientWidth, viewport?.width || window.innerWidth);
  const top = viewport?.offsetTop || 0;
  const left = viewport?.offsetLeft || 0;
  const height = viewport?.height || vh;
  // Prefer above — the composer sits at the bottom — but only when at least
  // a few rows fit; otherwise drop below. Either way the height is capped
  // by the REAL room on that side (minus edge clearance + anchor gap), so
  // the dialog can never run off-screen on short viewports.
  const aboveSpace = r.top - top;
  const belowSpace = top + height - r.bottom;
  const placeAbove = aboveSpace >= 200 || aboveSpace > belowSpace;
  const avail = (placeAbove ? aboveSpace : belowSpace) - 18;
  const maxH = Math.max(0, Math.min(Math.max(200, height * 0.45), 340, avail));
  popup.style.maxHeight = maxH + 'px';
  // Width follows the composer but stays inside the viewport (375px safe).
  const w = Math.min(Math.max(280, Math.round(Math.min(r.width, 520))), vw - 24);
  popup.style.width = w + 'px';
  popup.style.left = Math.max(left + 12, Math.min(Math.round(r.left), left + vw - w - 12)) + 'px';
  if (placeAbove) {
    popup.style.bottom = (vh - r.top + 6) + 'px';
    popup.style.top = '';
  } else {
    popup.style.top = (r.bottom + 6) + 'px';
    popup.style.bottom = '';
  }
}

let dismiss;

export function showComposerPopup(panel, initialFocus) {
  dismiss?.();
  const input = document.getElementById('message');
  const events = new AbortController();
  const options = { signal: events.signal, capture: true };
  const position = () => positionComposerPopup(panel, input.closest('.chat-input-bar') || input);
  function close(restoreFocus = false) {
    events.abort();
    panel.remove();
    dismiss = null;
    if (restoreFocus) input.focus({ preventScroll: true });
  }
  dismiss = close;
  panel.setAttribute('role', 'dialog');
  panel.querySelector('.skill-dismiss').onclick = () => close(true);
  document.body.append(panel);
  position();
  window.addEventListener('resize', position, options);
  window.visualViewport?.addEventListener('resize', position, options);
  window.visualViewport?.addEventListener('scroll', position, options);
  const outside = event => { if (!panel.contains(event.target)) close(); };
  document.addEventListener('pointerdown', outside, options);
  document.addEventListener('focusin', outside, options);
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || event.isComposing) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    close(true);
  }, options);
  initialFocus.focus({ preventScroll: true });
  return { close, signal: events.signal };
}
