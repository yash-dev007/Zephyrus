import { controls, trackPointer } from './windowPointer.js';

const windows = new WeakMap();
const visible = new Set();
const visibility = typeof IntersectionObserver === 'undefined' ? null : new IntersectionObserver(entries => {
  for (const { target, isIntersecting } of entries) {
    if (isIntersecting) {
      visible.add(target);
      fit(target);
    } else {
      visible.delete(target);
    }
  }
});
let hover, resizing;

export function clamp(value, min, max) {
  return Math.max(0, Math.min(max, Math.max(min, value)));
}

export function resizeRect(r, edges, dx, dy, minW, minH, vw, vh) {
  const left = edges.includes('w') ? clamp(r.left + dx, 0, r.right - minW) : r.left;
  const top = edges.includes('n') ? clamp(r.top + dy, 0, r.bottom - minH) : r.top;
  const right = edges.includes('e') ? clamp(r.right + dx, left + minW, vw) : r.right;
  const bottom = edges.includes('s') ? clamp(r.bottom + dy, top + minH, vh) : r.bottom;
  return { left, top, width: right - left, height: bottom - top };
}

function hit(e) {
  if (resizing || !e.target.closest || e.target.closest(controls + ', .edge-dock-resize-handle')) return;
  if (e.pointerType === 'touch' && !e.target.closest('.window-resize-grips')) return;
  const inside = e.target.closest('.window-resizable');
  // Allow a narrow outside grip without stealing presses from another window.
  const candidates = inside ? [inside] : visible;
  for (const content of candidates) {
    const config = windows.get(content);
    if (!config || config.locked() || content.closest('.modal-minimized, .hidden, [inert]')) continue;
    if (!inside && e.target.closest('.modal, .research-overlay') && !e.target.contains(content)) continue;
    const r = content.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const x = e.clientX, y = e.clientY;
    const edge = 8;
    if (x < r.left - edge || x > r.right + edge || y < r.top - edge || y > r.bottom + edge) continue;
    const horizontal = Math.min(Math.abs(x - r.left), Math.abs(x - r.right));
    const vertical = Math.min(Math.abs(y - r.top), Math.abs(y - r.bottom));
    if (Math.min(horizontal, vertical) > edge) continue;
    const ns = vertical <= 2 * edge ? (y < r.top + r.height / 2 ? 'n' : 's') : '';
    const ew = horizontal <= 2 * edge ? (x < r.left + r.width / 2 ? 'w' : 'e') : '';
    return { content, edges: ns + ew, config };
  }
}

function clearHover() {
  if (!hover) return;
  hover.target.style.cursor = hover.cursor;
  hover = null;
}

function onHover(e) {
  if (e.buttons || (!visible.size && visibility)) return;
  const grip = hit(e);
  const cursor = grip && grip.edges + '-resize';
  if (hover && hover.target === e.target && hover.target.style.cursor === cursor) return;
  clearHover();
  if (cursor) {
    hover = { target: e.target, cursor: e.target.style.cursor };
    e.target.style.cursor = cursor;
  }
}

function onDown(e) {
  const grip = hit(e);
  if (!grip) return;
  const { content, edges, config } = grip;
  const { minW, minH, storageKey } = config;
  let rect, previousCursor;
  trackPointer(e, content.contains(e.target) ? e.target : content, (x, y) => {
    if (!rect) {
      clearHover();
      resizing = true;
      content.style.animation = 'none';
      content.classList.add('window-resizing');
      rect = content.getBoundingClientRect();
      Object.assign(content.style, { position: 'fixed', margin: '0', transform: 'none',
        right: 'auto', bottom: 'auto', maxWidth: '100vw', maxHeight: '100vh' });
      previousCursor = document.body.style.cursor;
      document.body.classList.add('window-resizing-active');
      document.body.style.cursor = edges + '-resize';
    }
    const next = resizeRect(rect, edges, x - e.clientX, y - e.clientY, minW, minH, window.innerWidth, window.innerHeight);
    for (const key of ['left', 'top', 'width', 'height']) content.style[key] = next[key] + 'px';
  }, commit => {
    if (!rect) return;
    resizing = false;
    content.classList.remove('window-resizing');
    document.body.classList.remove('window-resizing-active');
    document.body.style.cursor = previousCursor;
    if (!commit || !storageKey) return;
    const r = content.getBoundingClientRect();
    try { localStorage.setItem(storageKey, JSON.stringify({ w: Math.round(r.width), h: Math.round(r.height) })); } catch {}
  });
}

function fit(content) {
  const config = windows.get(content);
  if (!config || config.locked() || resizing || content.closest('.modal-dragging') || content.style.position !== 'fixed') return;
  const r = content.getBoundingClientRect();
  if (!r.width || !r.height) return;
  if (r.left < 0 || r.right > window.innerWidth) content.style.left = clamp(r.left, 0, window.innerWidth - r.width) + 'px';
  if (r.top < 0 || r.bottom > window.innerHeight) content.style.top = clamp(r.top, 0, window.innerHeight - r.height) + 'px';
}

if (typeof document !== 'undefined') {
  document.addEventListener('pointerdown', onDown, true);
  document.addEventListener('pointermove', onHover, true);
  document.addEventListener('pointerout', clearHover, true);
  window.addEventListener('blur', clearHover);
  window.addEventListener('resize', () => {
    clearHover();
    requestAnimationFrame(() => document.querySelectorAll('.window-resizable').forEach(fit));
  });
}

export function makeWindowResizable(content, { minWidth = 320, minHeight = 200, isLocked, storageKey } = {}) {
  const locked = () => isLocked?.();
  // The browser decides whether to pan before pointer capture starts.
  if (navigator.maxTouchPoints && !windows.has(content)) {
    const grips = document.createElement('div');
    grips.className = 'window-resize-grips';
    grips.setAttribute('aria-hidden', 'true');
    for (const edge of ['top', 'right', 'bottom', 'left']) {
      const strip = document.createElement('div');
      strip.style[edge] = '0';
      strip.style[edge === 'top' || edge === 'bottom' ? 'height' : 'width'] = '7px';
      grips.append(strip);
    }
    content.append(grips);
    const align = () => { grips.style.translate = `${content.scrollLeft}px ${content.scrollTop}px`; };
    content.addEventListener('scroll', align, { passive: true });
    align();
  }
  windows.set(content, { locked, minW: minWidth, minH: minHeight, storageKey });
  content.classList.add('window-resizable');
  visibility?.observe(content);
  requestAnimationFrame(() => {
    if (locked() || !content.isConnected) return;
    try {
      const saved = storageKey && JSON.parse(localStorage.getItem(storageKey));
      if (Number.isFinite(saved?.w) && Number.isFinite(saved?.h)) {
        content.style.width = clamp(saved.w, minWidth, window.innerWidth) + 'px';
        content.style.height = clamp(saved.h, minHeight, window.innerHeight) + 'px';
        content.style.maxWidth = '100vw';
        content.style.maxHeight = '100vh';
      }
    } catch {}
    fit(content);
  });
}
