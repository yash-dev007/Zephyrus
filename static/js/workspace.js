// static/js/workspace.js
//
// Prefer the native folder picker on a local desktop. Remote clients browse
// the server filesystem in a modal. Both paths store a validated project
// folder, and show it as a removable pill in the chat input bar. While set, the
// chat and agent requests use it for file access and as the shell's starting directory.

import Storage, { KEYS } from './storage.js';
import uiModule from './ui.js';
import { makeWindowDraggable } from './windowDrag.js';

const API_BASE = window.location.origin;
// Same folder glyph as the overflow menu item + pill (not an emoji).
const _FOLDER_SVG = '<svg class="workspace-row-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/></svg>';
let _modal = null;
let _request = 0;
let _opener;
let _picking = false;
let _dockerLabel = '';
let _linkedLabel = '';

// The visible selection is tab-local. A different tab changing localStorage
// must not silently redirect a task, and storage may be unavailable.
let _workspace = Storage.get(KEYS.WORKSPACE, '') || '';

export function getWorkspace() {
  return _workspace;
}

// Recently used folders: re-picking your last project is the common case, so
// it must be one click, not a fresh dialog/browsing session every time.
// '/workspace' (the Docker mount alias) is not a real path — never stored.
const _RECENTS_KEY = KEYS.WORKSPACE_RECENTS || 'zephyrus-workspace-recents';
const _RECENTS_MAX = 5;

function _getRecents() {
  try {
    const raw = Storage.getJSON ? Storage.getJSON(_RECENTS_KEY, [])
      : JSON.parse(Storage.get(_RECENTS_KEY, '[]'));
    if (!Array.isArray(raw)) return [];
    return raw.filter(p => typeof p === 'string' && p && p !== '/workspace').slice(0, _RECENTS_MAX);
  } catch (_) {
    return [];
  }
}

function _rememberRecent(path) {
  if (!path || path === '/workspace') return;
  const recents = [path, ..._getRecents().filter(p => p !== path)].slice(0, _RECENTS_MAX);
  try { Storage.set(_RECENTS_KEY, JSON.stringify(recents)); } catch (_) {}
}

function _basename(p) {
  if (!p) return '';
  // Handle both POSIX (/) and Windows (\) separators.
  const parts = p.replace(/[\\/]+$/, '').split(/[\\/]/);
  return parts[parts.length - 1] || p;
}

// One display label for every surface (topbar crumb, workbench button, pill):
// the Docker mount alias '/workspace' must never render as the bare word
// 'workspace' — show the real project label, or the select call-to-action.
export function getWorkspaceLabel(path) {
  const p = path === undefined ? _workspace : (path || '');
  if (!p) return 'Select workspace';
  if (p === '/workspace') return _dockerLabel || 'Mounted folder';
  if (p === _workspace && _linkedLabel) return _linkedLabel;
  return _basename(p) || p;
}

// Workspace only applies to agent mode (it scopes the file/shell tools), so the
// pill + overflow entry are hidden in chat mode, like the bash toggle.
function _isChatMode() {
  const b = document.getElementById('mode-chat-btn');
  return !!(b && b.classList.contains('active'));
}

export function syncWorkspaceIndicator(path) {
  const chat = _isChatMode();
  const pill = document.getElementById('workspace-indicator-btn');
  const name = document.getElementById('workspace-indicator-name');
  const overflow = document.getElementById('overflow-workspace-btn');
  if (pill) {
    pill.style.display = (path && !chat) ? '' : 'none';
    pill.classList.toggle('active', !!path);
    if (path) pill.title = `Workspace: ${path}\nFile tools are confined here; shell commands start here but are not sandboxed and can reach outside it.\nClick to deselect.`;
  }
  if (path === '/workspace' && _dockerLabel) {
    if (pill) pill.title = _dockerLabel + ' (Docker /workspace)\nClick to deselect.';
    if (name) name.textContent = _dockerLabel;
  } else if (name) name.textContent = getWorkspaceLabel(path);
  if (overflow) {
    overflow.style.display = chat ? 'none' : '';
    overflow.classList.toggle('active', !!path);
  }
  // Recompute the "+" overflow dot (app.js owns updatePlusDot via this event).
  try { document.dispatchEvent(new CustomEvent('overflow-state-change')); } catch (_) {}
  // Keep the design-v1 topbar project crumb in sync with the workspace.
  if (typeof window._updateTopbarProject === 'function') {
    try { window._updateTopbarProject(path || '', getWorkspaceLabel(path || '')); } catch (_) {}
  }
}

// Called by the agent/chat mode toggle so the pill + overflow entry follow mode.
export function applyMode(_mode) {
  syncWorkspaceIndicator(getWorkspace());
}

export function setWorkspace(path, branch = '') {
  _workspace = path || '';
  _linkedLabel = branch;
  if (path) {
    Storage.set(KEYS.WORKSPACE, path);
    if (!branch) _rememberRecent(path);
  }
  else Storage.remove(KEYS.WORKSPACE);
  syncWorkspaceIndicator(path || '');
}

/**
 * Validate a manually entered path server-side, then persist the canonical
 * form. Returns {ok, path|null}. Without this, a typo / file path / deleted
 * folder / filesystem root would be stored and shown as active while the
 * backend silently refuses to bind it on every send.
 */
async function _vet(path) {
  try {
    const res = await fetch(`${API_BASE}/api/workspace/vet?path=${encodeURIComponent(path)}`, { credentials: 'same-origin' });
    if (!res.ok) return { ok: false, path: null };
    const data = await res.json();
    if (data.ok && data.path) {
      return { ok: true, path: data.path };
    }
    return { ok: false, path: null };
  } catch (e) {
    return { ok: false, path: null };
  }
}

export async function vetAndSetWorkspace(path) {
  const result = await _vet(path);
  if (result.ok) setWorkspace(result.path);
  return result;
}

export function clearWorkspace() {
  setWorkspace('');
  if (uiModule && uiModule.showToast) uiModule.showToast('Workspace cleared');
}

async function _load(path) {
  const url = `${API_BASE}/api/workspace/browse${path ? `?path=${encodeURIComponent(path)}` : ''}`;
  const res = await fetch(url, { credentials: 'same-origin' });
  if (!res.ok) throw new Error(`browse failed: ${res.status}`);
  return res.json();
}

async function _useFolder() {
  const button = _modal.querySelector('#workspace-use');
  if (button.disabled) return;
  const request = ++_request;
  const input = _modal.querySelector('#workspace-cur-path');
  const path = input.readOnly ? '/workspace' : input.value;
  button.disabled = true;
  const result = path === path.trim() ? await _vet(path) : {ok: false};
  if (request !== _request) return;
  button.disabled = false;
  if (!result.ok) {
    _modal.querySelector('#workspace-status').textContent = 'Choose an existing folder you can write to.';
    return;
  }
  setWorkspace(result.path);
  uiModule.showToast?.(`Workspace set: ${getWorkspaceLabel()}`);
  closeWorkspaceBrowser();
}

function _render(data) {
  const docker = Boolean(data.docker_workspace);
  if (docker) _dockerLabel = data.label || '';
  const input = _modal.querySelector('#workspace-cur-path');
  input.readOnly = docker;
  input.value = docker ? getWorkspaceLabel('/workspace') : data.path;
  input.title = data.path;
  input.scrollLeft = input.scrollWidth;
  _modal.querySelector('#workspace-clear').hidden = !getWorkspace();
  _modal.querySelector('#workspace-switch').hidden = !docker;
  _modal.querySelector('#workspace-use').disabled = data.selectable === false;
  _modal.querySelector('#workspace-status').textContent = data.selectable === false
    ? (docker ? 'Mounted folder unavailable. Check its write permissions.' : 'Choose a writable project folder inside this location.')
    : '';
  const up = _modal.querySelector('#workspace-up');
  up.hidden = !data.parent;
  up.onclick = () => _navigate(data.parent);
  const filter = _modal.querySelector('#workspace-filter');
  filter.value = '';
  filter.hidden = docker || data.dirs.length <= 8;

  const body = _modal.querySelector('#workspace-body');
  body.hidden = docker;
  body.scrollTop = 0;
  const recents = docker ? [] : _getRecents().filter(p => p !== data.path);
  function row(path, name, recent = false) {
    const detail = recent ? `<span class="workspace-recent-path">${uiModule.esc(path)}</span>`
      : path === getWorkspace() ? '<span class="workspace-current-tag">Current</span>' : '';
    return `<button type="button" class="workspace-row" data-name="${uiModule.esc(name.toLowerCase())}"
      data-path="${encodeURIComponent(path)}" title="${uiModule.esc(path)}">
      ${_FOLDER_SVG}<span>${uiModule.esc(name)}</span>${detail}</button>`;
  }
  body.innerHTML = (recents.length ? `<details><summary>Recent folders</summary>
    ${recents.map(p => row(p, _basename(p), true)).join('')}</details>` : '')
    + data.dirs.map(d => row(d.path, d.name)).join('')
    + `<div class="workspace-empty" ${data.dirs.length ? 'hidden' : ''}>${data.dirs.length ? 'No matching folders' : 'No subfolders'}</div>`
    + (data.truncated ? '<div class="workspace-empty">Only some folders are shown. Paste a full path to use another.</div>' : '');
  body.querySelectorAll('.workspace-row').forEach(button => {
    button.addEventListener('click', () => _navigate(decodeURIComponent(button.dataset.path)));
  });
}

async function _navigate(path) {
  const request = ++_request;
  const use = _modal.querySelector('#workspace-use');
  use.disabled = true;
  const status = _modal.querySelector('#workspace-status');
  status.textContent = 'Opening folder...';
  try {
    const data = await _load(path);
    if (request !== _request) return;
    _render(data);
    _modal.querySelector('#workspace-up').focus();
  } catch {
    if (request !== _request) return;
    status.textContent = 'Cannot open this folder. Check the path or choose another.';
  }
}

function _getModal() {
  if (_modal) return _modal;
  _modal = document.createElement('div');
  _modal.id = 'workspace-modal';
  _modal.style.zIndex = 'calc(var(--z-modal, 10000) + 100)';
  _modal.style.pointerEvents = 'auto';
  _modal.className = 'modal';
  _modal.style.display = 'none';
  _modal.innerHTML = `
    <div class="modal-content" role="dialog" aria-modal="true" aria-labelledby="workspace-title">
      <div class="modal-header">
        <h4 id="workspace-title">Choose a project folder</h4>
        <button class="close-btn" id="workspace-close" aria-label="Close"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
      </div>
      <p class="muted workspace-note">Zephyrus can read and edit files here. Shell commands start here and can access other folders.</p>
      <div class="workspace-location">
        <button type="button" id="workspace-up" hidden>Up</button>
        <input type="text" class="styled-prompt-input workspace-cur" id="workspace-cur-path"
               aria-label="Project folder path" spellcheck="false" autocomplete="off" autocapitalize="off"
               placeholder="Paste a folder path" />
      </div>
      <input type="search" class="styled-prompt-input workspace-filter" id="workspace-filter"
             aria-label="Filter folders" placeholder="Filter folders" hidden />
      <div class="modal-body workspace-body" id="workspace-body"></div>
      <div id="workspace-status" role="status"></div>
      <div class="modal-footer workspace-footer">
        <button type="button" class="confirm-btn confirm-btn-secondary workspace-clear" id="workspace-clear" hidden>Disconnect</button>
        <button type="button" class="confirm-btn confirm-btn-secondary" id="workspace-switch" hidden>Switch folder</button>
        <button type="button" class="confirm-btn confirm-btn-primary" id="workspace-use">Use this folder</button>
      </div>
    </div>`;
  document.body.appendChild(_modal);
  _modal.querySelector('#workspace-switch').addEventListener('click', () => {
    closeWorkspaceBrowser();
    _pickFolder(true);
  });
  _modal.querySelector('#workspace-close').addEventListener('click', closeWorkspaceBrowser);
  _modal.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      event.stopPropagation();
      closeWorkspaceBrowser();
    }
  });
  const input = _modal.querySelector('#workspace-cur-path');
  input.addEventListener('input', () => {
    ++_request;
    _modal.querySelector('#workspace-status').textContent = '';
    _modal.querySelector('#workspace-use').disabled = !input.value.trim();
    _modal.querySelector('#workspace-body').hidden = true;
    _modal.querySelector('#workspace-filter').hidden = true;
  });
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter') _useFolder();
  });
  _modal.querySelector('#workspace-filter').addEventListener('input', event => {
    const q = event.target.value.trim().toLowerCase();
    const body = _modal.querySelector('#workspace-body');
    const recent = body.querySelector('details');
    if (recent) recent.hidden = !!q;
    const rows = body.querySelectorAll(':scope > .workspace-row');
    rows.forEach(row => { row.hidden = !row.dataset.name.includes(q); });
    body.querySelector('.workspace-empty').hidden = [...rows].some(row => !row.hidden);
  });
  _modal.querySelector('#workspace-use').addEventListener('click', _useFolder);
  _modal.querySelector('#workspace-clear').addEventListener('click', () => {
    clearWorkspace();
    closeWorkspaceBrowser();
  });
  const content = _modal.querySelector('.modal-content');
  const header = _modal.querySelector('.modal-header');
  if (content && header) makeWindowDraggable(_modal, { content, header });
  return _modal;
}

async function _waitForWindowsFolder(ticket) {
  let switching = false;
  const deadline = Date.now() + 10 * 60 * 1000;
  uiModule.showToast?.('Choose a project in the Windows folder dialog.');
  while (Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 1000));
    let result;
    try {
      const response = await fetch(API_BASE + '/api/workspace/pick/' + encodeURIComponent(ticket), {
        credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(5000),
      });
      if (response.status >= 500) continue;
      result = await response.json();
      if (!response.ok || result.state === 'error') {
        uiModule.showError(result.detail || 'Could not reconnect to the workspace.');
        return;
      }
    } catch (_) {
      // Docker recreates the app during a switch. Keep the existing chat in place.
      continue;
    }
    if (result.state === 'cancelled') return;
    if (result.state === 'switching' && !switching) {
      switching = true;
      uiModule.showToast?.('Switching projects. Waiting for Docker to restart Zephyrus...');
    }
    if (result.state === 'selected') {
      _dockerLabel = result.label || '';
      setWorkspace(result.path);
      uiModule.showToast?.('Workspace set to ' + (_dockerLabel || result.path));
      return;
    }
  }
  uiModule.showError('The Windows picker timed out. Reopen the folder picker to check the mount.');
}

export async function openWorkspaceBrowser() {
  if (!_picking) _opener = document.activeElement;
  return _pickFolder(false);
}

async function _pickFolder(changeMount) {
  if (_picking) return;
  _picking = true;
  const initial = getWorkspace();
  try {
    const mounted = changeMount ? null : await _load('').catch(() => null);
    if (!changeMount) {
      if (initial !== getWorkspace()) return;
      if (mounted?.docker_workspace && mounted.selectable) {
        _getModal().style.display = 'flex';
        _render(mounted);
        _modal.querySelector('#workspace-use').focus();
        return;
      }
    }
    const res = await fetch(`${API_BASE}/api/workspace/pick`, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: initial }),
    });
    const data = await res.json();
    if (!res.ok) {
      uiModule.showError(data.detail || 'Could not choose a project folder.');
      return;
    }
    if (initial !== getWorkspace()) return;
    if (data.ticket) {
      await _waitForWindowsFolder(data.ticket);
      return;
    }
    if (data.native) {
      if (data.path) setWorkspace(data.path);
      return; // Cancel keeps the existing selection.
    }
    if (data.picker_offline) {
      // Docker deployment without its host helper: the Windows dialog lives
      // in a separate desktop process, so say so instead of failing silently.
      uiModule.showError('Windows folder picker is not running. Double-click "Start Workspace Picker.cmd" in the Zephyrus folder, then try again.');
    }
    const current = initial && !mounted?.docker_workspace ? await _load(initial).catch(() => null) : null;
    const folder = current || mounted || await _load('');
    if (initial !== getWorkspace()) return;
    _getModal().style.display = 'flex';
    _render(folder);
    if (initial && !current && !folder.docker_workspace) {
      _modal.querySelector('#workspace-status').textContent = 'Previous folder unavailable. Showing your home folder.';
    }
    _modal.querySelector('#workspace-close').focus();
  } catch (_) {
    uiModule.showError('Could not reach the workspace picker.');
    return;
  } finally {
    _picking = false;
  }
}

export function closeWorkspaceBrowser() {
  ++_request;
  if (_modal) _modal.style.display = 'none';
  _opener?.focus();
}

export function initWorkspace() {
  // Restore persisted workspace into the pill on load.
  syncWorkspaceIndicator(getWorkspace());
  const restored = getWorkspace();
  if (/^zephyrus-[a-f0-9-]{36}$/i.test(_basename(restored))) {
    fetch('/api/workspace/git', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({path: restored, action: 'info'}), cache: 'no-store',
    }).then(res => res.ok && res.json()).then(data => {
      if (data?.linked && getWorkspace() === restored) {
        _linkedLabel = data.branch;
        syncWorkspaceIndicator(restored);
      }
    }).catch(() => {});
  }
  if (getWorkspace() === '/workspace') {
    _load('/workspace').then(data => {
      if (data.docker_workspace && getWorkspace() === '/workspace') {
        _dockerLabel = data.label || '';
        syncWorkspaceIndicator(getWorkspace());
      }
    }).catch(() => {});
  }
  const overflow = document.getElementById('overflow-workspace-btn');
  if (overflow) overflow.addEventListener('click', openWorkspaceBrowser);
  // The pill is the deselect control (as before): one click clears the
  // workspace. Changing folder lives on the topbar/workbench picker buttons
  // and the modal's Disconnect button.
  const pill = document.getElementById('workspace-indicator-btn');
  if (pill) pill.addEventListener('click', clearWorkspace);
}

export default { initWorkspace, openWorkspaceBrowser, getWorkspace, getWorkspaceLabel, setWorkspace, vetAndSetWorkspace, clearWorkspace, syncWorkspaceIndicator, applyMode };
