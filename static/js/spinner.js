import { createIndicator } from './loadingIndicator.js';

/**
 * Shared loading states. Every animation renders the square-blocks loader
 * (the app's one loading language). The old round canvas whirlpool and the
 * sinewave line are gone; legacy callers passing 'whirlpool' / 'wave' /
 * 'sinewave' still get the square-blocks loader with the same API.
 */

class Spinner {
  constructor(message = "AI is processing", style = "right", animation = "banter") {
    this.message = message;
    this.style = style; // "left", "right", "clean", or "inline"
    // Keep the old whirlpool layout semantics: style 'inline' on a whirlpool
    // caller appended only the indicator (the label was already rendered by
    // the caller), so don't duplicate it.
    this._legacyWhirlpool = animation === 'whirlpool';
    this._legacyInline = this._legacyWhirlpool && style !== 'left' && style !== 'right';
    this.isRunning = false;
    this.element = null;
  }

  /**
   * Create and return the spinner HTML element
   */
  createElement() {
    const span = document.createElement('span');
    // ai-spinner-whirlpool is kept as a styling hook for the old callers
    // that nudge/size the spinner inside buttons (see style.css).
    span.className = 'ai-spinner ai-spinner-banter' + (this._legacyWhirlpool ? ' ai-spinner-whirlpool' : '');
    span.setAttribute('role', 'status');
    span.setAttribute('aria-live', 'polite');
    span.style.setProperty('--zeph-loader-play-state', this.isRunning ? 'running' : 'paused');
    // Legacy whirlpool callers defaulted to 18px; keep that default so
    // existing button/overlay layouts do not shrink. Banter callers stay 12px.
    // Text color comes from .ai-spinner (--fg-muted) in style.css.
    const size = this._wpSize || (this._legacyWhirlpool ? 18 : 12);
    const indicator = createIndicator(size);
    if (this._legacyWhirlpool) span.style.minHeight = '0';
    const label = document.createElement('span');
    label.className = 'ai-spinner-banter__label';
    this._msgSpan = label;
    if (this.style === 'clean' || this._legacyInline) span.appendChild(indicator);
    else if (this.style === 'left') span.append(indicator, label);
    else span.append(label, indicator);
    this.element = span;
    this.updateDisplay();
    return span;
  }

  /**
   * Update the spinner display
   */
  updateDisplay() {
    if (!this.element) return;

    if (this._msgSpan) this._msgSpan.textContent = this.message;
    this.element.setAttribute('aria-label', this.message || 'Loading');
  }

  /**
   * Start the spinner animation
   */
  start() {
    if (this.isRunning) return;
    this.isRunning = true;

    if (this.element) this.element.style.setProperty('--zeph-loader-play-state', 'running');
  }

  /**
   * Stop the spinner
   */
  stop() {
    this.isRunning = false;
    if (this.element) this.element.style.setProperty('--zeph-loader-play-state', 'paused');
  }

  /**
   * Update the message while spinner is running
   */
  updateMessage(newMessage) {
    this.message = newMessage;
    this.updateDisplay();
  }

  /**
   * Update the spinner label text
   */
  updateLabel(newMessage) {
    this.updateMessage(newMessage);
  }

  /**
   * Destroy the spinner and clean up
   */
  destroy() {
    this.stop();
    if (this.element && this.element.parentNode) {
      this.element.parentNode.removeChild(this.element);
    }
    this.element = null;
    this._msgSpan = null;
  }
}

/**
 * Create a new spinner instance
 */
export function create(message, style = "right", animation = "banter") {
  return new Spinner(message, style, animation);
}

/**
 * Create a standalone square-blocks spinner (replaces the old round whirlpool).
 * Returns { element, start(), stop(), destroy() }
 */
export function createWhirlpool(size = 24) {
  const sp = new Spinner('', 'clean', 'whirlpool');
  sp._wpSize = size;
  const el = sp.createElement();
  // wrap in a div matching the old .spinner-whirlpool layout hooks
  const wrap = document.createElement('div');
  wrap.className = 'spinner-whirlpool';
  wrap.style.cssText = `width:${size}px;height:${size}px;margin:8px auto;`;
  wrap.appendChild(el);
  sp.start();
  return { element: wrap, stop: () => sp.stop(), destroy: () => sp.destroy() };
}

/**
 * Chip-trace loader for block-level loading states (library grids, panels,
 * page-level waits). Adapted from Uiverse.io by Vosoone: circuit traces
 * pulse inward toward the Zephyrus mark, with an optional status line fed
 * by the caller's message. Animation is pure CSS (see .zeph-chip-loader),
 * so there is no rAF loop to clean up — callers can just replace the
 * element with results.
 */
const CHIP_TRACES = [
  'M100 100 H200 V210 H326',
  'M80 180 H180 V230 H326',
  'M60 260 H150 V250 H326',
  'M100 350 H200 V270 H326',
  'M700 90 H560 V210 H474',
  'M740 160 H580 V230 H474',
  'M720 250 H590 V250 H474',
  'M680 340 H570 V270 H474',
];
const CHIP_DOTS = [
  [100, 100], [80, 180], [60, 260], [100, 350],
  [700, 90], [740, 160], [720, 250], [680, 340],
];

class ChipLoader {
  constructor(message = '') {
    this.message = message;
    this.isRunning = false;
    this.element = null;
    this._statusEl = null;
  }

  createElement() {
    const wrap = document.createElement('div');
    wrap.className = 'zeph-chip-loader';
    wrap.setAttribute('role', 'status');
    wrap.setAttribute('aria-label', this.message || 'Loading');
    const traces = CHIP_TRACES.map(d =>
      `<path d="${d}" class="zeph-chip-trace-bg"></path>` +
      `<path d="${d}" class="zeph-chip-trace-flow"></path>`
    ).join('');
    const dots = CHIP_DOTS.map(([cx, cy]) =>
      `<circle cx="${cx}" cy="${cy}" r="5" class="zeph-chip-dot"></circle>`
    ).join('');
    wrap.innerHTML =
      `<svg viewBox="0 0 800 500" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">` +
      `<g>${traces}</g>` +
      `<image href="/static/icons/Zephyrus-Mark.png" x="350" y="185" width="100" height="110"></image>` +
      `<g>${dots}</g>` +
      `</svg>` +
      `<div class="zeph-chip-status"></div>`;
    this._statusEl = wrap.querySelector('.zeph-chip-status');
    this._statusEl.textContent = this.message;
    this.element = wrap;
    return wrap;
  }

  start() {
    this.isRunning = true;
    if (this.element) {
      this.element.style.animationPlayState = 'running';
      this.element.querySelectorAll('*').forEach((el) => { el.style.animationPlayState = 'running'; });
    }
  }

  stop() {
    this.isRunning = false;
    if (this.element) {
      this.element.style.animationPlayState = 'paused';
      this.element.querySelectorAll('*').forEach((el) => { el.style.animationPlayState = 'paused'; });
    }
  }

  updateMessage(newMessage) {
    this.message = newMessage;
    if (this._statusEl) this._statusEl.textContent = newMessage;
  }

  updateLabel(newMessage) {
    this.updateMessage(newMessage);
  }

  destroy() {
    this.stop();
    if (this.element && this.element.parentNode) {
      this.element.parentNode.removeChild(this.element);
    }
    this.element = null;
    this._statusEl = null;
  }
}

/**
 * Create a chip-trace loader. Returns { element, start(), stop(),
 * destroy(), updateMessage() } mirroring the Spinner interface.
 */
export function createChipLoader(message = '') {
  const loader = new ChipLoader(message);
  const element = loader.createElement();
  loader.start();
  return {
    element,
    stop: () => loader.stop(),
    destroy: () => loader.destroy(),
    updateMessage: (m) => loader.updateMessage(m),
    updateLabel: (m) => loader.updateLabel(m),
  };
}

/**
 * A consistent inline loading row for list/library empty-states: a label plus
 * the square-blocks spinner. Returns a detached element.
 */
export function createLoadingRow(text = 'Loading…', size = 16) {
  const sp = new Spinner('', 'clean', 'whirlpool');
  sp._wpSize = size;
  const indicator = sp.createElement();
  const row = document.createElement('div');
  row.className = 'lib-loading-row';
  const label = document.createElement('span');
  label.textContent = text;
  row.appendChild(label);
  row.appendChild(indicator);
  sp.start();
  return row;
}

export { Spinner, ChipLoader, createIndicator };

const spinnerModule = { create, createIndicator, createWhirlpool, createLoadingRow, createChipLoader, Spinner, ChipLoader };
export default spinnerModule;
