import { state } from './state.js';

export function wireCanvasEvents({ canvasArea, beginDraw, continueDraw, endDraw, updateBrushCursor }) {
  // Mouse — mousedown stays on the canvas; mousemove/up are bound to
  // the WINDOW so a drag can continue (and end) past the canvas edge.
  // Critical for the Resize tool where users overshoot.
  state.mainCanvas.addEventListener('mousedown', beginDraw);
  window.addEventListener('mousemove', continueDraw);
  window.addEventListener('mouseup', endDraw);
  // Lasso can start OUTSIDE the canvas — fallback mousedown on the
  // surrounding canvas-area so the user can begin a lasso path in
  // the empty space around the image. Other tools stay canvas-only.
  canvasArea.addEventListener('mousedown', (e) => {
    if (state.tool !== 'lasso') return;
    if (e.target === state.mainCanvas) return; // already handled
    beginDraw(e);
  });
  state.mainCanvas.addEventListener('mouseenter', (e) => {
    if (['brush', 'eraser', 'inpaint', 'lasso', 'clone'].includes(state.tool)) updateBrushCursor(e);
  });
  state.mainCanvas.addEventListener('mouseleave', () => {
    // Only hide the brush-cursor overlay on leave — DO NOT end the
    // drag, so the user can drag a resize handle past the canvas edge.
    if (state.cursorEl) state.cursorEl.style.display = 'none';
  });


  // Press-and-drag in the empty space AROUND the canvas pans the
  // canvas + overlay via CSS transform. Works even when the image
  // fits the viewport (no scroll needed). Skips presses on the canvas
  // itself (the canvas owns its own drawing input) or on UI elements
  // above it.
  let panning = false;
  let pid = null;
  let startX = 0, startY = 0;
  const getOffset = () => {
    const v = canvasArea.dataset.panX || '0';
    const u = canvasArea.dataset.panY || '0';
    return { x: parseFloat(v) || 0, y: parseFloat(u) || 0 };
  };
  const applyOffset = (x, y) => {
    canvasArea.dataset.panX = String(x);
    canvasArea.dataset.panY = String(y);
    const t = `translate3d(${x}px, ${y}px, 0)`;
    state.mainCanvas.style.transform = t;
    if (state.transformOverlay) state.transformOverlay.style.transform = t;
  };
  canvasArea.addEventListener('pointerdown', (e) => {
    if (state.tool === 'lasso') return;
    if (e.target === state.mainCanvas || e.target === state.transformOverlay) return;
    if (e.target.closest('button, input, .ge-adj-popup, .ge-transform-popup, .ge-fx-popup, .ge-inpaint-popup, .ge-controls, .ge-right-panel, .ge-fx-menu')) return;
    // During an active transform the corner/rotation handles render
    // OUTSIDE the canvas (over the surrounding area), and the overlay is
    // pointer-events:none — so a grab on an outside handle lands here.
    // Route it to the transform tool (getHandleAt works in image space,
    // even for points beyond the canvas) instead of panning the canvas.
    if (state.transformActive) {
      beginDraw(e);
      // Only swallow the event (skip pan) if a handle was grabbed OR the
      // layer-move fallback engaged; otherwise let the pan logic below
      // run so empty space still pans while the transform tool is open.
      if (state.transformHandle || state.moving) return;
    }
    const off = getOffset();
    panning = true;
    pid = e.pointerId;
    startX = e.clientX - off.x;
    startY = e.clientY - off.y;
    try { canvasArea.setPointerCapture(pid); } catch {}
    canvasArea.style.cursor = 'grabbing';
    e.preventDefault();
  });
  canvasArea.addEventListener('pointermove', (e) => {
    if (!panning || e.pointerId !== pid) return;
    applyOffset(e.clientX - startX, e.clientY - startY);
  });
  const endPan = () => {
    if (!panning) return;
    panning = false;
    try { canvasArea.releasePointerCapture(pid); } catch {}
    pid = null;
    canvasArea.style.cursor = '';
  };
  canvasArea.addEventListener('pointerup', endPan);
  canvasArea.addEventListener('pointercancel', endPan);
  // Reset offset whenever zoom/fit changes the canvas size.
  canvasArea._resetPan = () => applyOffset(0, 0);
}
