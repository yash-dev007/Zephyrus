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
let _pendingFolderClick = null;

function _cancelFolderClick() {
  if (_pendingFolderClick !== null) {
    clearTimeout(_pendingFolderClick);
    _pendingFolderClick = null;
  }
}
let _picking = false;
let _dockerLabel = '';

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

function _forgetRecent(path) {
  const recents = _getRecents().filter(p => p !== path);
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
  if (p === '/workspace') return _dockerLabel || 'Select workspace';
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

export function setWorkspace(path) {
  _workspace = path || '';
  if (path) {
    Storage.set(KEYS.WORKSPACE, path);
    _rememberRecent(path);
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
export async function vetAndSetWorkspace(path) {
  try {
    const res = await fetch(`${API_BASE}/api/workspace/vet?path=${encodeURIComponent(path)}`, { credentials: 'same-origin' });
    if (!res.ok) return { ok: false, path: null };
    const data = await res.json();
    if (data.ok && data.path) {
      setWorkspace(data.path);
      return { ok: true, path: data.path };
    }
    return { ok: false, path: null };
  } catch (e) {
    return { ok: false, path: null };
  }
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

function _crumbTrail(path) {
  if (!path || path === '/workspace') return [];
  const win = /^[A-Za-z]:/.test(path);
  const parts = path.replace(/[\\/]+$/, '').split(/[\\/]+/).filter(Boolean);
  const out = [];
  let cur = '';
  parts.forEach((part, i) => {
    if (i === 0) cur = win ? part + '\\' : '/' + part;
    else cur = cur.endsWith('\\') || cur.endsWith('/') ? cur + part : cur + (win ? '\\' : '/') + part;
    out.push({ label: part, path: cur });
  });
  return out;
}

async function _useFolder(path) {
  _cancelFolderClick();
  if (!path) return false;
  const result = await vetAndSetWorkspace(path);
  if (!result.ok) {
    _forgetRecent(path);
    return false;
  }
  uiModule.showToast?.(`Workspace set: ${_basename(result.path)}`);
  closeWorkspaceBrowser();
  return true;
}

function _render(data) {
  _cancelFolderClick();
  const body = _modal.querySelector('#workspace-body');
  const pathEl = _modal.querySelector('#workspace-cur-path');
  if (pathEl) {
    // Reflect the resolved (realpath) location back into the editable field.
    pathEl.readOnly = Boolean(data.docker_workspace);
    pathEl.value = data.path;
    pathEl.title = data.path;
  }
  const filterEl = _modal.querySelector('#workspace-filter');
  if (filterEl) filterEl.value = '';
  const filterWrap = _modal.querySelector('.workspace-filter-wrap');
  if (filterWrap) filterWrap.hidden = Boolean(data.docker_workspace);
  const clearBtn = _modal.querySelector('#workspace-clear');
  if (clearBtn) clearBtn.hidden = !getWorkspace();

  const crumbsEl = _modal.querySelector('#workspace-crumbs');
  if (crumbsEl) {
    const trail = _crumbTrail(data.path);
    crumbsEl.hidden = !trail.length;
    crumbsEl.innerHTML = trail.map((c, i) =>
      `<button type="button" class="workspace-crumb${i === trail.length - 1 ? ' active' : ''}" data-path="${encodeURIComponent(c.path)}">${uiModule.esc(c.label)}</button>`
    ).join('<span class="workspace-crumb-sep">›</span>');
    crumbsEl.querySelectorAll('.workspace-crumb').forEach((crumb) => {
      crumb.addEventListener('click', () => _navigate(decodeURIComponent(crumb.dataset.path)));
    });
  }

  const recentsEl = _modal.querySelector('#workspace-recents');
  if (recentsEl) {
    const recents = data.docker_workspace ? [] : _getRecents().filter(p => p !== getWorkspace());
    recentsEl.hidden = !recents.length;
    recentsEl.innerHTML = recentsEl.hidden ? '' :
      '<div class="workspace-section-title">Recent</div>' + recents.map(p =>
        `<div class="workspace-row workspace-recent" data-path="${encodeURIComponent(p)}" title="${uiModule.esc(p)}">${_FOLDER_SVG}<span>${uiModule.esc(_basename(p))}</span><span class="workspace-recent-path">${uiModule.esc(p)}</span></div>`
      ).join('');
    recentsEl.querySelectorAll('.workspace-recent').forEach((row) => {
      row.addEventListener('click', async () => {
        if (!(await _useFolder(decodeURIComponent(row.dataset.path)))) {
          uiModule.showError('That recent folder is no longer available.');
          _navigate(pathEl ? pathEl.value : '');
        }
      });
    });
  }

  let rows = '';
  if (data.parent) {
    rows += `<div class="workspace-row workspace-up" data-name=".." data-path="${encodeURIComponent(data.parent)}">↑ ..</div>`;
  }
  for (const d of data.dirs) {
    // Backend supplies the full child path (os.path.join → cross-platform).
    const current = d.path === getWorkspace() ? '<span class="workspace-current-tag">current</span>' : '';
    rows += `<div class="workspace-row" data-name="${uiModule.esc(d.name.toLowerCase())}" data-path="${encodeURIComponent(d.path)}" title="${uiModule.esc(d.path)}">${_FOLDER_SVG}<span>${uiModule.esc(d.name)}</span>${current}</div>`;
  }
  if (data.truncated) {
    rows += '<div class="workspace-empty">Too many folders to list. Filter above or type a path to jump in.</div>';
  }
  if (!data.dirs.length && !data.parent) rows = '<div class="workspace-empty">No subfolders</div>';
  _modal.querySelector('.workspace-note').hidden = Boolean(data.docker_workspace);
  const switchBtn = _modal.querySelector('#workspace-switch');
  if (switchBtn) switchBtn.hidden = !data.docker_workspace;
  if (data.docker_workspace) {
    _dockerLabel = data.label || '';
    const message = data.selectable
      ? 'Use the mounted project or choose another folder on the host.'
      : 'Docker workspace unavailable. Check the project mount and its write permissions.';
    rows = '<div class="workspace-empty">' + message + '</div>';
  }
  body.innerHTML = rows || '<div class="workspace-empty">No subfolders</div>';
  body.querySelectorAll('.workspace-row').forEach((row) => {
    const path = decodeURIComponent(row.dataset.path);
    // Keep the original row mounted until the double-click window closes.
    row.addEventListener('click', () => {
      _cancelFolderClick();
      _pendingFolderClick = setTimeout(() => {
        _pendingFolderClick = null;
        _navigate(path);
      }, 400);
    });
    row.addEventListener('dblclick', async () => {
      _cancelFolderClick();
      if (!(await _useFolder(path))) {
        uiModule.showError('Choose an existing, writable project folder.');
      }
    });
  });
  // Filesystem roots (and sensitive dirs) can be browsed through but never
  // bound as the workspace; the backend rejects them too.
  const useBtn = _modal.querySelector('#workspace-use');
  if (useBtn) {
    useBtn.disabled = data.selectable === false;
    useBtn.title = data.selectable === false ? 'This folder cannot be used as a workspace' : '';
  }
}

async function _navigate(path) {
  _cancelFolderClick();
  try {
    _render(await _load(path));
  } catch (e) {
    if (uiModule && uiModule.showError) uiModule.showError('Could not open folder');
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
    <div class="modal-content">
      <div class="modal-header">
        <h4><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:6px"><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/></svg>Select workspace</h4>
        <button class="close-btn" id="workspace-close" aria-label="Close"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
      </div>
      <input type="text" class="styled-prompt-input workspace-cur" id="workspace-cur-path"
             spellcheck="false" autocomplete="off" autocapitalize="off" autocorrect="off"
             placeholder="Type or paste a folder path, then press Enter" />
      <div class="workspace-crumbs" id="workspace-crumbs" hidden></div>
      <div class="workspace-recents" id="workspace-recents" hidden></div>
      <label class="workspace-filter-wrap"><input type="search" class="styled-prompt-input workspace-filter" id="workspace-filter"
             spellcheck="false" autocomplete="off" placeholder="Filter folders in this directory…" /></label>
      <p class="muted workspace-note">Click a folder to open it, <strong>double-click to use it as workspace</strong>. File tools are <strong>confined</strong> to this folder. Shell commands start here but are <strong>not sandboxed</strong> and can reach outside it. A workspace scopes the tools; it is not a security boundary.</p>
      <div class="modal-body workspace-body" id="workspace-body"></div>
      <div class="modal-footer workspace-footer">
        <button type="button" class="confirm-btn confirm-btn-secondary workspace-clear" id="workspace-clear" hidden>Clear workspace</button>
        <button type="button" class="confirm-btn confirm-btn-secondary" id="workspace-switch" hidden>Choose another folder</button>
        <button type="button" class="confirm-btn confirm-btn-secondary" id="workspace-cancel">Cancel</button>
        <button type="button" class="confirm-btn confirm-btn-primary" id="workspace-use">Use this folder</button>
      </div>
    </div>`;
  document.body.appendChild(_modal);
  _modal.querySelector('#workspace-switch').addEventListener('click', () => {
    closeWorkspaceBrowser();
    _pickFolder(true);
  });
  _modal.querySelector('#workspace-close').addEventListener('click', closeWorkspaceBrowser);
  _modal.querySelector('#workspace-cancel').addEventListener('click', closeWorkspaceBrowser);
  // Editable path bar: Enter selects a typed/pasted folder; if it cannot be
  // used as a workspace, fall back to browsing into it.
  _modal.querySelector('#workspace-cur-path').addEventListener('input', (event) => {
    _modal.querySelector('#workspace-use').disabled = !event.target.value.trim();
  });
  _modal.querySelector('#workspace-cur-path').addEventListener('keydown', async (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      const v = e.target.value.trim();
      if (v && !(await _useFolder(v))) _navigate(v);
    }
  });
  _modal.querySelector('#workspace-filter').addEventListener('input', (event) => {
    const q = event.target.value.trim().toLowerCase();
    _modal.querySelectorAll('.workspace-row[data-name]').forEach((row) => {
      row.style.display = !q || row.dataset.name.includes(q) ? '' : 'none';
    });
  });
  _modal.querySelector('#workspace-use').addEventListener('click', async () => {
    const typed = _modal.querySelector('#workspace-cur-path').value.trim();
    if (!typed) return;
    if (!(await _useFolder(typed))) {
      uiModule.showError('Choose an existing, writable project folder.');
    }
  });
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
  return _pickFolder(false);
}

async function _pickFolder(changeMount) {
  if (_picking) return;
  _picking = true;
  const initial = getWorkspace();
  try {
    if (!changeMount) {
      const mounted = await _load('').catch(() => null);
      if (initial !== getWorkspace()) return;
      if (mounted?.docker_workspace && mounted.selectable) {
        _getModal().style.display = 'flex';
        _render(mounted);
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
  } catch (_) {
    uiModule.showError('Could not reach the workspace picker.');
    return;
  } finally {
    _picking = false;
  }
  const modal = _getModal();
  modal.querySelector('#workspace-use').disabled = true;
  modal.style.display = 'flex';
  try {
    _render(await _load(getWorkspace() || ''));
  } catch (e) {
    if (uiModule && uiModule.showError) uiModule.showError('Could not browse folders');
  }
}

export function closeWorkspaceBrowser() {
  _cancelFolderClick();
  if (_modal) _modal.style.display = 'none';
}

export function initWorkspace() {
  // Restore persisted workspace into the pill on load.
  syncWorkspaceIndicator(getWorkspace());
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
  // and the modal's Clear button.
  const pill = document.getElementById('workspace-indicator-btn');
  if (pill) pill.addEventListener('click', clearWorkspace);
}

export default { initWorkspace, openWorkspaceBrowser, getWorkspace, getWorkspaceLabel, setWorkspace, vetAndSetWorkspace, clearWorkspace, syncWorkspaceIndicator, applyMode };
