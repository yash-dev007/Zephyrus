// skills.js — Skills tab in the Memory modal.
//
// Skills are SKILL.md files (frontmatter + body) under data/skills/.
// This UI supports: list, search, view (read SKILL.md), edit (replace
// content), publish/draft toggle, delete, and "run as slash" via the
// /<skill-name> path.

import { findSkillDuplicates } from './skillDuplicates.js';
import { bindSkillForm, startSkill } from './skillForm.js';
import { composeWithSkill, loadSkillSlashCatalog, openSkillPicker } from './slashCommands.js';
import uiModule from './ui.js';
import * as spinnerModule from './spinner.js';
import { bindMenuDismiss, dismissOrRemove } from './escMenuStack.js';
import { topPortalZ } from './toolWindowZOrder.js';

const API = window.location.origin;
let skills = [];
let loaded = false;
let availableNames = new Set();
let discoveredGlobal = null;

function refreshAvailability() {
  loadSkillSlashCatalog(true).catch(() => {
    uiModule.showError('Chat availability could not be checked. Reopen Skills to retry.');
  });
}

function _resetSkillFilters() {
  document.getElementById('skills-search').value = '';
  document.getElementById('skills-sort').value = 'sort:' + _skillsSort;
  _showDraftsOnly = _showPublishedOnly = false;
  _confMax = null;
  if (_selectMode) _exitSelectMode();
}

function showSkillNotice(container, message, label, action) {
  const notice = document.createElement('div');
  notice.className = 'skill-notice';
  notice.setAttribute('role', 'status');
  const button = document.createElement('button');
  button.className = 'memory-toolbar-btn';
  button.textContent = label;
  button.onclick = action;
  notice.append(message, button);
  container.replaceChildren(notice);
}
let _loadPromise = null;

function esc(s) { return uiModule.esc(String(s ?? '')); }

let _pendingFocusSkill = null;
let _cascadeNext = false;   // set true to play the domino-in entrance on the next render

function _playSkillsCascade(container = document.getElementById('skills-list')) {
  if (!container || !container.querySelector('.skill-card')) return false;
  container.classList.remove('doclib-just-opened');
  void container.offsetWidth;
  container.classList.add('doclib-just-opened');
  setTimeout(() => container.classList.remove('doclib-just-opened'), 900);
  return true;
}

// Cache the request itself so opening and editing a card can share a read.
// A refreshed list starts a new snapshot, including markdown changed by audits.
const _mdCache = new Map();

function _fetchSkillMarkdown(name) {
  if (_mdCache.has(name)) return _mdCache.get(name);
  const request = (async () => {
    const res = await fetch(`${API}/api/skills/${encodeURIComponent(name)}/markdown`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (typeof data.markdown !== 'string') throw new Error('Invalid skill markdown response');
    return data.markdown;
  })().catch(error => {
    if (_mdCache.get(name) === request) _mdCache.delete(name);
    throw error;
  });
  _mdCache.set(name, request);
  return request;
}

export async function loadSkills(cascade = false) {
  // Play the domino-in entrance on this load (set when the tab is opened,
  // not for the silent re-loads after an edit/delete).
  if (cascade && document.querySelector('#skills-list .skill-md-editor')) return;
  if (cascade) _cascadeNext = true;
  if (_loadPromise) return _loadPromise;
  refreshAvailability();
  _loadPromise = (async () => {
    try {
      const discoveredReq = fetch(`${API}/api/skills/discovered`)
        .then(r => (r.ok ? r.json() : null))
        .catch(() => null);
      const [res, discoveredData] = await Promise.all([
        fetch(`${API}/api/skills`),
        discoveredReq,
      ]);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (!Array.isArray(data.skills)) throw new Error('Invalid skills list response');
      discoveredGlobal = discoveredData;
      // Dedupe by name (case-insensitive) — the API has occasionally
      // returned the same skill twice (built-in shadow + user copy, or
      // a write-then-read race), and rendering both made the duplicate
      // detector mark BOTH entries as the "recommended" keeper.
      const _seen = new Set();
      skills = data.skills.filter(sk => {
        const k = String(sk?.name || sk?.id || '').toLowerCase();
        if (!k || _seen.has(k)) return false;
        _seen.add(k);
        return true;
      });
      duplicateGroups = null;
      _loadSkillApprovalThreshold();
      _mdCache.clear();
      loaded = true;
      renderSkillsList();
      renderGlobalPanel();
      updateCount();
      if (_pendingFocusSkill) {
        _focusSkillRow(_pendingFocusSkill);
        _pendingFocusSkill = null;
      }
      // If a background audit is running, re-show its progress panel.
      if (!_auditPoll && !_auditStarting) {
        _fetchAuditStatus().then(st => {
          if (st?.status === 'running' && !_auditStarting && !_auditPoll) _monitorAudit(st);
        }).catch(() => {});
      }
    } catch (e) {
      console.error('Failed to load skills:', e);
      loaded = false;
      const list = document.getElementById('skills-list');
      list?.closest('.admin-card')?.classList.remove('skills-has-expanded');
      if (list) showSkillNotice(list, 'Could not load skills.', 'Retry', () => loadSkills());
    } finally {
      _loadPromise = null;
    }
  })();
  return _loadPromise;
}

async function _refreshSkillsAfterWrite() {
  if (_loadPromise) await _loadPromise;
  return loadSkills();
}

function _focusSkillRow(name) {
  setTimeout(() => {
    const card = document.querySelector(`.skill-card[data-skill-name="${CSS.escape(name)}"]`);
    if (!card) return;
    card.scrollIntoView({ behavior: 'smooth', block: 'center' });
    card.classList.add('skill-row-flash');
    setTimeout(() => card.classList.remove('skill-row-flash'), 2000);
    // Expand it so the linked skill opens to its SKILL.md directly.
    _expandSkillCard(card, name);
    card.querySelector('.skill-card-textcol').focus();
  }, 200);
}

// Open the Memory modal → Skills tab → focus a specific skill row.
// Used by the chat anchor-link delegate ([name](#skill-<name>)).
export function openSkill(name) {
  if (name) _resetSkillFilters();
  _pendingFocusSkill = name || null;
  // Open the memory modal if not already open.
  const memBtn = document.getElementById('tool-memory-btn');
  if (memBtn) memBtn.click();
  // Switch to the skills tab (triggers lazy loadSkills()).
  setTimeout(() => {
    const tab = document.querySelector('.memory-tab[data-memory-tab="skills"]');
    if (tab) {
      tab.click();
      if (!name) document.querySelector('#skills-list .skill-md-editor, #skills-search')?.focus();
    } else loadSkills();
  }, 120);
}

let _skillsSort = 'confidence';
let _showDraftsOnly = false;
let _showPublishedOnly = false;
let _confMax = null;   // confidence ceiling filter (%, e.g. 90 = show ≤90%); null = off
let _selectMode = false;
const _selectedNames = new Set();
let _skillApprovalThreshold = 0.85;

function updateCount() {
  const el = document.getElementById('skills-count');
  if (el) el.textContent = skills.length || '0';
  const elH = document.getElementById('skills-count-h2');
  if (elH) elH.textContent = skills.length + ' skill' + (skills.length === 1 ? '' : 's');
}

function _sortSkills(list) {
  const arr = list.slice();
  if (_skillsSort === 'confidence') {
    arr.sort((a, b) => (b.confidence || 0) - (a.confidence || 0) || (a.name || '').localeCompare(b.name || ''));
  } else if (_skillsSort === 'uses') {
    arr.sort((a, b) => (b.uses || 0) - (a.uses || 0) || (a.name || '').localeCompare(b.name || ''));
  } else if (_skillsSort === 'recent') {
    arr.sort((a, b) => (b.updated_at || b.created_at || 0) - (a.updated_at || a.created_at || 0));
  } else {
    arr.sort((a, b) => (a.name || '').localeCompare(b.name || ''));
  }
  return arr;
}

function _matches(sk, query) {
  const q = query.toLowerCase();
  return (
    (sk.name || '').toLowerCase().includes(q) ||
    (sk.description || '').toLowerCase().includes(q) ||
    (sk.when_to_use || sk.problem || '').toLowerCase().includes(q) ||
    (sk.category || '').toLowerCase().includes(q) ||
    (sk.origin_path || '').toLowerCase().includes(q) ||
    (sk.tags || []).some(t => (t || '').toLowerCase().includes(q))
  );
}

function _statusPill(sk) {
  const s = sk.status || (sk._legacy ? 'legacy' : 'draft');
  if (s === 'published') return '<span class="memory-cat-badge skill-status-pill" data-status="published" style="background:color-mix(in srgb, var(--accent, #4ade80) 30%, transparent)">published</span>';
  if (s === 'draft')     return '<span class="memory-cat-badge skill-status-pill" data-status="draft" style="background:color-mix(in srgb, var(--fg) 14%, transparent)">draft</span>';
  return `<span class="memory-cat-badge skill-status-pill" data-status="${esc(s)}" style="opacity:0.6">${esc(s)}</span>`;
}

// Show a "teacher" badge for skills written by the auto-escalation
// teacher loop. Lets the user tell at-a-glance which procedures were
// hand-authored vs auto-generated so they can audit (and demote /
// edit / publish) before trusting them.
function _sourcePill(sk) {
  if (sk.source !== 'teacher-escalation') return '';
  const teacher = sk.teacher_model || 'teacher';
  return `<span class="memory-cat-badge" title="Created by teacher escalation: ${esc(teacher)}" style="background:color-mix(in srgb, var(--color-warning, #f0ad4e) 22%, transparent);">teacher-created</span>`;
}

function _globalBadge(sk) {
  if (!(sk.read_only || sk.source === 'external')) return '';
  return '<span class="memory-cat-badge skill-global-badge" title="Read-only global skill">Global</span>';
}

function _auditModelPills(sk) {
  const worker = sk.audit_worker_model || '';
  const teacher = sk.audit_teacher_model || '';
  let html = '';
  if (worker) {
    html += `<span class="memory-cat-badge skill-model-pill skill-model-student" title="Last audited by default audit model: ${esc(worker)}">audit</span>`;
  }
  if (sk.audit_by_teacher || teacher) {
    const title = teacher
      ? `Teacher rewrote this skill; audit model passed after the rewrite. Teacher: ${teacher}`
      : 'Teacher rewrote this skill; audit model passed after the rewrite.';
    html += `<span class="memory-cat-badge skill-model-pill skill-model-teacher" title="${esc(title)}">teacher-fixed</span>`;
  }
  return html;
}

function _necessityKind(sk) {
  const nec = sk && sk.necessity;
  if (sk && sk._duplicateGroup) return 'duplicate';
  if (!nec || nec.necessary !== false) return null;
  const reason = String(nec.reason || '').toLowerCase();
  const redundant = (nec.redundant_with || []).filter(Boolean);
  if (redundant.length || /duplicat|redundan|overlap|same skill|same procedure/.test(reason)) return 'duplicate';
  if (/trivial|generic|capable assistant|without a saved|not need|unnecessary/.test(reason)) return 'trivial';
  return 'irrelevant';
}

function _necessityPill(sk) {
  const kind = _necessityKind(sk);
  if (!kind) return '';
  const nec = sk.necessity || {};
  const dup = (nec.redundant_with || []).filter(Boolean);
  const label = kind === 'duplicate' ? (sk._duplicateGroup ? `duplicate #${sk._duplicateGroup}` : 'duplicate')
    : kind === 'trivial' ? 'generic'
    : 'possibly-irrelevant';
  const group = sk._duplicateNames || [];
  const why = sk._duplicateGroup
    ? `Duplicate group #${sk._duplicateGroup}. Recommended keep: ${sk._duplicateKeepName}. Group: ${group.join(', ')}`
    : (nec.reason || 'May not be worth keeping') + (dup.length ? ' | overlaps: ' + dup.join(', ') : '');
  return `<span class="memory-cat-badge skill-necessity-pill skill-necessity-${kind}" title="${esc(why)}">${label}</span>`;
}

function _duplicatePriorityPill(sk) {
  if (!sk._duplicateGroup) return '';
  if (sk._duplicateKeep) {
    return `<span class="memory-cat-badge skill-duplicate-keep" title="Best duplicate candidate by published status, uses, confidence, and specificity">recommended</span>`;
  }
  return `<span class="memory-cat-badge skill-duplicate-lower" title="Lower-priority duplicate. Suggested keeper: ${esc(sk._duplicateKeepName || '')}">lower-priority</span>`;
}

// Verified-by-test indicators shown next to the confidence %. A check when a
// test/audit run passed; a graduation-cap when the teacher model had to
// rewrite the skill to make it pass. SVG (no Unicode emoji).
function _auditMarks(sk) {
  let html = '';
  if (sk.audit_verdict === 'pass') {
    html += `<span class="skill-verified" title="Passed an automated test"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg></span>`;
  }
  if (sk.audit_by_teacher) {
    const teacher = sk.audit_teacher_model ? `: ${sk.audit_teacher_model}` : '';
    html += `<span class="skill-teachermark" title="Teacher rewrote this skill; audit model passed after the rewrite${esc(teacher)}"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 10L12 5 2 10l10 5 10-5z"/><path d="M6 12v5c0 1 3 2 6 2s6-1 6-2v-5"/></svg></span>`;
  }
  return html;
}

// Confidence → colour. 90%+ is solidly green, scaling down through
// yellow/orange to red at 50% and below (hue 120→0 over 90→50).
function _confColor(conf) {
  const hue = Math.max(0, Math.min(120, ((conf - 50) / 40) * 120));
  return `hsl(${Math.round(hue)}, 70%, 42%)`;
}

// Shared action icons (collapsed kebab menu + expanded footer use the same).
const _ICON = {
  del:   '<polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>',
  edit:  '<path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/>',
  approve: '<polyline points="20 6 9 17 4 12"/>',
  unpublish: '<path d="M5 12l5 5L20 7"/>',
  test:  '<polygon points="5 3 19 12 5 21 5 3"/>',
};
function _svg(paths, { fill = 'none', size = 13 } = {}) {
  const stroke = fill === 'currentColor' ? '' : 'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"';
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="${fill}" ${stroke} style="vertical-align:-2px;flex-shrink:0;">${paths}</svg>`;
}

// Kebab dropdown for a collapsed skill card — same actions + icons as the
// expanded footer (Publish/Unpublish · Edit · Delete).
function _openSkillMenu(btn, card, name) {
  document.querySelectorAll('.skill-kebab-menu').forEach(dismissOrRemove);
  const menu = document.createElement('div');
  menu.className = 'skill-kebab-menu';
  const mk = (paths, label, opts, onClick) => {
    const item = document.createElement('button');
    item.className = 'skill-kebab-item' + (opts && opts.danger ? ' danger' : '');
    item.innerHTML = _svg(paths, opts) + `<span>${label}</span>`;
    item.addEventListener('click', (e) => { e.stopPropagation(); close(); onClick(); });
    menu.appendChild(item);
  };
  if (card.dataset.skillStatus === 'published') mk(_ICON.unpublish, 'Unpublish', {}, () => _setSkillStatus(name, 'draft'));
  else mk(_ICON.approve, 'Publish', {}, () => _setSkillStatus(name, 'published'));
  // Select — moved up to 2nd so it sits next to Publish/Unpublish
  // (bulk actions cluster at the top of the menu).
  const selItem = document.createElement('button');
  selItem.className = 'skill-kebab-item';
  selItem.innerHTML = '<svg class="memory-select-btn-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="flex-shrink:0;"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="3" fill="currentColor" stroke="none"/></svg><span>Select</span>';
  selItem.addEventListener('click', (e) => {
    e.stopPropagation();
    close();
    if (!_selectMode) _enterSelectMode();
    _selectedNames.add(name);
    renderSkillsList();
  });
  menu.appendChild(selItem);

  mk(_ICON.edit, 'Edit', {}, async () => {
    if (!card.classList.contains('doclib-card-expanded')) await _expandSkillCard(card, name);
    _toggleSkillEdit(card, name);
  });
  mk(_ICON.test, 'Test', {}, () => _testSkill(card, name));
  // Audit kicks off the bulk audit-all loop (test → judge → fix → retry → demote).
  mk(_ICON.test, 'Audit', {}, () => _auditAllSkills());
  mk(_ICON.del, 'Delete', { danger: true }, () => _deleteSkill(name, card));

  document.body.appendChild(menu);
  // Override the CSS z-index (100002) with a value derived from the live
  // tool-window stack so the kebab menu stays above its modal even after the
  // bring-to-front counter climbs past the static value (#4720).
  menu.style.zIndex = String(topPortalZ());
  const r = btn.getBoundingClientRect();
  menu.style.top = (r.bottom + 4) + 'px';
  menu.style.right = Math.max(6, window.innerWidth - r.right) + 'px';
  const mr = menu.getBoundingClientRect();
  if (mr.bottom > window.innerHeight - 6) {
    menu.style.top = Math.max(6, r.top - mr.height - 4) + 'px';
  }
  if (mr.left < 6) {
    menu.style.right = Math.max(6, window.innerWidth - 6 - mr.width) + 'px';
  }
  const mr2 = menu.getBoundingClientRect();
  if (mr2.bottom > window.innerHeight - 6) {
    menu.style.maxHeight = Math.max(80, window.innerHeight - 12 - mr2.top) + 'px';
    menu.style.overflowY = 'auto';
  }
  const close = bindMenuDismiss(menu, () => { menu.remove(); }, (ev) => !menu.contains(ev.target));
}

function _getFilteredSkills() {
  const query = (document.getElementById('skills-search')?.value || '').toLowerCase();
  let filtered = query ? skills.filter(sk => _matches(sk, query)) : skills;
  if (_showDraftsOnly) {
    filtered = filtered.filter(sk => (sk.status || 'draft') !== 'published');
  }
  if (_showPublishedOnly) {
    filtered = filtered.filter(sk => (sk.status || 'draft') === 'published');
  }
  if (_confMax != null) {
    // "≤ X%" — surface the lower-confidence skills that may need review.
    filtered = filtered.filter(sk => Math.round((sk.confidence || 0) * 100) <= _confMax);
  }
  return _sortSkills(filtered);
}

function _updatePublishButton(button, published) {
  button.innerHTML = _svg(published ? _ICON.unpublish : _ICON.approve, { size: 11 })
    + (published ? 'Unpublish' : 'Publish');
  button.title = published ? 'Move back to draft' : 'Publish — appears in the skills index';
  button.style.color = published ? '' : 'var(--color-success, #4caf50)';
}

function _buildSkillCard(sk, dm) {
  const name = sk.name || sk.id;
  if (dm) {
    sk._duplicateGroup = dm.group;
    sk._duplicateKeep = dm.keep;
    sk._duplicateKeepName = dm.keepName;
    sk._duplicateNames = dm.names;
  } else {
    delete sk._duplicateGroup;
    delete sk._duplicateKeep;
    delete sk._duplicateKeepName;
    delete sk._duplicateNames;
  }
  const conf = Math.round((sk.confidence || 0) * 100);
  const uses = Number(sk.uses) || 0;
  const matched = Number(sk.matched) || 0;
  const isPublished = (sk.status === 'published');
  const isGlobal = !!(sk.read_only || sk.source === 'external');
  const confColor = _confColor(conf);

  const card = document.createElement('div');
  card.className = 'doclib-card skill-card' + (isGlobal ? ' skill-card-global' : '');
  card.dataset.skillName = name;
  card.dataset.skillStatus = sk.status || 'draft';
  card.dataset.readOnly = isGlobal ? '1' : '0';

  const checked = _selectedNames.has(name) ? 'checked' : '';
  const cbHtml = _selectMode && !isGlobal
    ? `<input type="checkbox" class="memory-select-cb skill-select-cb" data-name="${esc(name)}" ${checked} style="margin-right:6px;flex-shrink:0;cursor:pointer;" />`
    : '';

  // Collapsed header bar: dot · name (wraps) · [pills (right) · stats · menu].
  const header = document.createElement('div');
  header.className = 'doclib-card-header skill-card-header';
  header.innerHTML = `
    ${cbHtml}
    <div class="skill-card-textcol">
      <code class="skill-card-name">${esc(name)}</code>
      ${sk.description ? `<div class="skill-card-desc">${esc(sk.description)}</div>` : ''}
      ${isGlobal && sk.origin_path ? `<div class="skill-card-path" title="${esc(sk.origin_path)}">${esc(sk.origin_path)}</div>` : ''}
    </div>
    <div class="skill-card-right">
      ${isGlobal ? _globalBadge(sk) : _statusPill(sk)}
      ${_sourcePill(sk)}
      ${_auditModelPills(sk)}
      ${_necessityPill(sk)}
      ${_duplicatePriorityPill(sk)}
      <span class="skill-stats" title="used ${uses}× (opened/invoked) · matched ${matched}× (offered in prompt)">${_auditMarks(sk)}<span class="skill-conf" style="color:${confColor};">${conf}%</span> · ${uses} uses</span>
      <span class="skill-chevron-up" title="Collapse"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="18 15 12 9 6 15"/></svg></span>
      ${isGlobal ? '' : '<button class="skill-kebab-btn" title="Actions" aria-label="Actions"><svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="12" cy="19" r="1.6"/></svg></button>'}
    </div>
  `;
  const title = header.querySelector('.skill-card-textcol');
  if (!_selectMode) {
    title.tabIndex = 0;
    title.setAttribute('role', 'button');
    title.setAttribute('aria-expanded', 'false');
    title.addEventListener('keydown', event => {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      event.preventDefault();
      title.click();
    });
    const use = document.createElement('button');
    use.className = 'memory-toolbar-btn skill-use';
    use.textContent = 'Use in chat';
    use.dataset.name = name;
    use.hidden = !availableNames.has(name);
    use.setAttribute('aria-label', 'Use ' + name + ' in chat');
    use.onclick = () => {
      document.getElementById('close-memory-modal').click();
      composeWithSkill(name);
    };
    const kebabBtn = header.querySelector('.skill-kebab-btn');
    if (kebabBtn) kebabBtn.before(use);
    else header.appendChild(use);
  }
  card.appendChild(header);

  // Kebab dropdown (collapsed-bar quick actions: same set + icons as the
  // expanded footer). Clicking the kebab opens it; it doesn't expand.
  const kebabBtn = header.querySelector('.skill-kebab-btn');
  if (kebabBtn) {
    kebabBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      _openSkillMenu(e.currentTarget, card, name);
    });
  }

  // Preview (hidden until expanded) — SKILL.md goes here + footer.
  const preview = document.createElement('div');
  preview.className = 'doclib-card-preview skill-card-preview';
  const pre = document.createElement('pre');
  pre.className = 'skill-md-pre';
  pre.textContent = '';  // filled on expand
  preview.appendChild(pre);

  // Footer: Approve/Unpublish on the left, destructive delete on the right.
  const actions = document.createElement('div');
  actions.className = 'doclib-card-expanded-actions';

  const delBtn = document.createElement('button');
  delBtn.className = 'doclib-card-text-btn doclib-card-action-btn doclib-card-text-btn-danger';
  delBtn.innerHTML = '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:3px;"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/></svg>Delete';
  delBtn.addEventListener('click', (e) => { e.stopPropagation(); _deleteSkill(name, card); });

  const editBtn = document.createElement('button');
  editBtn.className = 'doclib-card-text-btn doclib-card-action-btn';
  editBtn.dataset.act = 'edit';
  editBtn.innerHTML = '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:3px;"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>Edit';
  editBtn.addEventListener('click', (e) => { e.stopPropagation(); _toggleSkillEdit(card, name); });

  const pubBtn = document.createElement('button');
  pubBtn.className = 'doclib-card-text-btn doclib-card-action-btn';
  _updatePublishButton(pubBtn, isPublished);
  pubBtn.dataset.act = 'publish';
  pubBtn.addEventListener('click', e => {
    e.stopPropagation();
    _setSkillStatus(name, card.dataset.skillStatus === 'published' ? 'draft' : 'published');
  });

  // Test/audit this one skill — same action that's in the kebab, surfaced in
  // the footer too so it's not buried under the "⋯" menu.
  const testBtn = document.createElement('button');
  testBtn.className = 'doclib-card-text-btn doclib-card-action-btn';
  testBtn.innerHTML = _svg(_ICON.test, { size: 11 }) + 'Test';
  testBtn.title = 'Test this skill — run it + AI judge';
  testBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    // Immediate visual feedback: previously the click looked like nothing
    // happened because _testSkill awaits a status fetch before overwriting
    // the preview — so users would tap a second time. Mark the button as
    // pending right away so the first tap is obviously registered.
    if (testBtn.dataset.busy === '1') return;  // also dedupe rapid double-tap
    testBtn.dataset.busy = '1';
    testBtn.disabled = true;
    const _origHTML = testBtn.innerHTML;
    testBtn.innerHTML = _svg(_ICON.test, { size: 11 }) + 'Starting…';
    Promise.resolve(_testSkill(card, name)).finally(() => {
      // The preview gets overwritten by _testSkill, which removes the
      // testBtn from the DOM. The cleanup below only matters if the
      // button still exists (e.g. _testSkill bailed early).
      if (document.body.contains(testBtn)) {
        testBtn.disabled = false;
        testBtn.dataset.busy = '';
        testBtn.innerHTML = _origHTML;
      }
    });
  });

  const rightGroup = document.createElement('div');
  rightGroup.className = 'doclib-action-group';
  const btnRow = document.createElement('div');
  btnRow.className = 'doclib-action-btn-row';
  btnRow.appendChild(testBtn);
  btnRow.appendChild(editBtn);
  btnRow.appendChild(delBtn);
  rightGroup.appendChild(btnRow);

  if (isGlobal) {
    const note = document.createElement('div');
    note.className = 'skill-global-readonly-note';
    note.textContent = `Read-only global skill${sk.origin ? ' (' + sk.origin + ')' : ''} · ${sk.origin_path || ''}`;
    actions.appendChild(note);
  } else {
    actions.appendChild(pubBtn);
    actions.appendChild(rightGroup);
  }
  preview.appendChild(actions);
  card.appendChild(preview);

  // Click to expand/collapse (unless in select mode → toggle checkbox).
  card.addEventListener('click', (e) => {
    if (e.target.closest('button, input, textarea')) return;
    // While editing, a click on the card body (outside the textarea) must
    // NOT collapse the card — that silently discards unsaved edits. Only
    // Save/Cancel exit edit mode.
    if (card.querySelector('.skill-md-editor')) return;
    if (_selectMode) {
      const cb = card.querySelector('.skill-select-cb');
      if (cb) { cb.checked = !cb.checked; cb.dispatchEvent(new Event('change')); }
      return;
    }
    _expandSkillCard(card, name);
  });


  card.dataset.skillSection = 'user';
  return card;
}

// Search and sorting must not change which skill is recommended to keep.
let duplicateGroups;

function renderSkillsList() {
  const container = document.getElementById('skills-list');
  if (!container) return;
  // Re-render rebuilds the cards (none expanded), so clear the expand flag
  // on the admin-card or it would keep the toolbar hidden with nothing open.
  container.closest('.admin-card')?.classList.remove('skills-has-expanded');

  container.querySelectorAll('.doclib-card-expanded').forEach(_collapseSkillCardEl);
  container.querySelectorAll('.skill-test-running').forEach(card => _setCardRunning(card, false));
  const sorted = _getFilteredSkills();
  duplicateGroups ??= findSkillDuplicates(skills);
  if (!sorted.length) {
    const selectBtn = document.getElementById('skills-select-btn');
    if (selectBtn) selectBtn.disabled = true;
    if (_selectMode) _exitSelectMode();
    if (skills.length) {
      showSkillNotice(container, 'No skills match your search or filter.', 'Clear filters', () => {
        _resetSkillFilters();
        renderSkillsList();
        document.getElementById('skills-search').focus();
      });
    } else if (loaded) {
      showSkillNotice(container, 'Try saving a routine, like turning meeting notes into action items.', 'Create your first skill', startSkill);
    }
    return;
  }

  const selectBtn = document.getElementById('skills-select-btn');
  if (selectBtn) selectBtn.disabled = false;

  container.classList.add('doclib-grid');
  const fragment = document.createDocumentFragment();
  for (const sk of sorted) fragment.appendChild(_buildSkillCard(sk, duplicateGroups.get(sk.name || sk.id)));
  container.replaceChildren(fragment);

  // Domino-in cascade when the Skills tab is (re)opened — same sleek
  // staggered entrance the document/chat library uses (.doclib-just-opened
  // → section-domino-in on each .doclib-card child). Only consumes the flag
  // set on tab-open, so search/sort/edit re-renders stay instant.
  if (_cascadeNext) {
    _cascadeNext = false;
    _playSkillsCascade(container);
  }

  if (_selectMode) {
    const updateSelection = () => {
      const all = document.getElementById('skills-select-all');
      const selectable = sorted.filter(sk => !(sk.read_only || sk.source === 'external'));
      if (all) all.checked = selectable.length > 0 && selectable.every(sk => _selectedNames.has(sk.name || sk.id));
      _updateBulkBar();
    };
    container.querySelectorAll('.skill-select-cb').forEach(cb => {
      cb.addEventListener('change', () => {
        if (cb.checked) _selectedNames.add(cb.dataset.name);
        else _selectedNames.delete(cb.dataset.name);
        updateSelection();
      });
    });
    updateSelection();
  }
}

// ---- Discovered global skills panel ----

function _globalRowHtml(c) {
  const name = c.name || '';
  const origin = c.origin || '';
  const enabled = !!c.enabled;
  const active = !!c.active;
  const reason = c.skip_reason || '';
  const showReason = !active && reason && !reason.startsWith('disabled by');
  const description = c.description || '';
  const path = c.origin_path || '';
  return `
    <div class="skills-global-row${active ? '' : ' is-disabled'}" data-global-row="${esc(origin)}:${esc(name)}">
      <div class="skills-global-main">
        <div class="skills-global-title">
          <code>${esc(name)}</code>
          <span class="skills-global-origin">${esc(origin)}</span>
          ${showReason ? `<span class="skills-global-reason" title="${esc(reason)}">${esc(reason)}</span>` : ''}
        </div>
        ${description ? `<div class="skills-global-desc" title="${esc(description)}">${esc(description)}</div>` : ''}
        ${path ? `<div class="skills-global-path" title="${esc(path)}">${esc(path)}</div>` : ''}
      </div>
      <div class="skills-global-actions">
        <button type="button" class="memory-toolbar-btn" data-global-preview="${esc(name)}" data-origin="${esc(origin)}" aria-label="Preview ${esc(name)}">Preview</button>
        <label class="admin-switch" title="${enabled ? 'Enabled' : 'Disabled'} — toggle for the agent">
          <input type="checkbox" data-global-toggle="${esc(origin)}:${esc(name)}" data-origin="${esc(origin)}" data-name="${esc(name)}" ${enabled ? 'checked' : ''} aria-label="Enable ${esc(name)}" />
          <span class="admin-slider"></span>
        </label>
      </div>
      <pre class="skills-global-preview hidden" data-global-preview-body="${esc(origin)}:${esc(name)}"></pre>
    </div>`;
}

function renderGlobalPanel() {
  const panel = document.getElementById('skills-global-panel');
  if (!panel) return;
  const data = discoveredGlobal;
  const candidates = Array.isArray(data?.candidates) ? data.candidates : [];
  const skipped = Array.isArray(data?.skipped) ? data.skipped : [];
  if (!data || data.feature_enabled === false || (!candidates.length && !skipped.length)) {
    panel.classList.add('hidden');
    panel.replaceChildren();
    return;
  }
  const roots = Array.isArray(data.roots) ? data.roots : [];
  const rootPaths = roots.map(r => `${r.origin}: ${r.path}`).join(' · ');
  const problemSkipped = skipped.filter(s => !String(s.reason || '').startsWith('disabled by'));
  const enabledCount = candidates.filter(c => !!c.enabled).length;
  const summaryBits = [`${candidates.length} found`, `${enabledCount} enabled`];
  if (problemSkipped.length) summaryBits.push(`${problemSkipped.length} skipped`);
  let storedOpen = null;
  try { storedOpen = localStorage.getItem('zephyrus.globalSkillsPanelOpen'); } catch {}
  const open = storedOpen === null ? candidates.length <= 6 : storedOpen === '1';
  const skippedHtml = problemSkipped.length
    ? `<details class="skills-global-skipped">
        <summary>Skipped, and why (${problemSkipped.length})</summary>
        ${problemSkipped.map(s => `<div class="skills-global-skip-row">
          ${s.name ? `<code>${esc(s.name)}</code>` : ''}
          <span class="skills-global-skip-path">${esc(s.origin_path || s.path || '')}</span>
          <span class="skills-global-skip-reason">${esc(s.reason || '')}</span>
        </div>`).join('')}
      </details>`
    : '';
  panel.innerHTML = `
    <div class="skills-global-head">
      <button type="button" class="skills-global-toggle" data-global-panel-toggle aria-expanded="${open}" aria-controls="skills-global-body" title="${esc(rootPaths)}">
        <svg class="skills-global-chevron" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
        <span class="skills-global-heading">Discovered global skills</span>
        <span class="skills-global-summary">${esc(summaryBits.join(' · '))}</span>
        <span class="skills-global-toggle-label">${open ? 'Hide' : 'Show'}</span>
      </button>
    </div>
    <div class="skills-global-body${open ? '' : ' hidden'}" id="skills-global-body">
      ${rootPaths ? `<div class="skills-global-roots" title="${esc(rootPaths)}">${esc(rootPaths)}</div>` : ''}
      <div class="skills-global-grid">${candidates.map(_globalRowHtml).join('')}</div>
      ${skippedHtml}
    </div>`;
  panel.classList.remove('hidden');

  const toggleBtn = panel.querySelector('[data-global-panel-toggle]');
  const body = panel.querySelector('.skills-global-body');
  if (toggleBtn && body) {
    toggleBtn.addEventListener('click', () => {
      const nextOpen = body.classList.contains('hidden');
      body.classList.toggle('hidden', !nextOpen);
      toggleBtn.setAttribute('aria-expanded', String(nextOpen));
      const label = toggleBtn.querySelector('.skills-global-toggle-label');
      if (label) label.textContent = nextOpen ? 'Hide' : 'Show';
      try { localStorage.setItem('zephyrus.globalSkillsPanelOpen', nextOpen ? '1' : '0'); } catch {}
    });
  }

  panel.querySelectorAll('input[data-global-toggle]').forEach(input => {
    input.addEventListener('change', async () => {
      const origin = input.dataset.origin;
      const name = input.dataset.name;
      const enabled = input.checked;
      input.disabled = true;
      try {
        const res = await fetch(`${API}/api/skills/discovered/toggle`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ origin, name, enabled }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        uiModule.showToast(`${name} ${enabled ? 'enabled' : 'disabled'}`);
        await loadSkills();
      } catch (e) {
        input.checked = !enabled;
        input.disabled = false;
        uiModule.showError('Could not update global skill: ' + e.message);
      }
    });
  });
  panel.querySelectorAll('button[data-global-preview]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const name = btn.dataset.globalPreview;
      const origin = btn.dataset.origin;
      const key = `${origin}:${name}`;
      const body = panel.querySelector(`[data-global-preview-body="${CSS.escape(key)}"]`);
      if (!body) return;
      if (!body.classList.contains('hidden')) {
        body.classList.add('hidden');
        btn.textContent = 'Preview';
        return;
      }
      if (!body.dataset.loaded) {
        btn.disabled = true;
        try {
          const url = `${API}/api/skills/${encodeURIComponent(name)}/markdown?origin=${encodeURIComponent(origin)}`;
          const res = await fetch(url, { credentials: 'same-origin' });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const data = await res.json();
          body.textContent = data.markdown || '(empty)';
          body.dataset.loaded = '1';
        } catch (e) {
          uiModule.showError('Could not preview global skill: ' + e.message);
          return;
        } finally {
          btn.disabled = false;
        }
      }
      body.classList.remove('hidden');
      btn.textContent = 'Hide preview';
    });
  });
}

// ---- Card expand / edit / actions ----

// Collapse an expanded skill card: drop the class AND clear the inline
// heights skills.js pinned on the card/preview/<pre> (otherwise a collapsed
// card keeps its full expanded height) and detach its resize listener.
function _collapseSkillCardEl(c) {
  c.querySelector('.skill-card-textcol')?.setAttribute('aria-expanded', 'false');
  c.classList.remove('doclib-card-expanded', 'skill-expand-instant');
  c.style.removeProperty('height');
  const pv = c.querySelector('.doclib-card-preview');
  const pr = c.querySelector('.skill-md-pre') || c.querySelector('.skill-md-editor');
  if (pv) { pv.style.removeProperty('height'); pv.style.removeProperty('flex'); pv.style.removeProperty('max-height'); }
  if (pr) { pr.style.removeProperty('height'); pr.style.removeProperty('flex'); }
}

async function _expandSkillCard(card, name) {
  const grid = card.closest('.doclib-grid');
  const adminCard = card.closest('.admin-card');
  // Toggle collapse if already open.
  if (card.classList.contains('doclib-card-expanded')) {
    _collapseSkillCardEl(card);
    if (adminCard) adminCard.classList.remove('skills-has-expanded');
    return;
  }
  // Were we already showing another expanded card? If so this is a SWITCH,
  // not a fresh open — skip the fade-in. The fade reveals the previous card
  // collapsing behind the new (semi-transparent) one, which read as a jump.
  const switching = !!(grid && grid.querySelector('.doclib-card-expanded'));
  // Collapse any other expanded sibling (full cleanup, not just the class).
  if (grid) grid.querySelectorAll('.doclib-card-expanded').forEach(_collapseSkillCardEl);
  card.classList.add('doclib-card-expanded');
  card.querySelector('.skill-card-textcol').setAttribute('aria-expanded', 'true');
  if (switching) card.classList.add('skill-expand-instant');
  if (adminCard) adminCard.classList.add('skills-has-expanded');
  if (grid) grid.scrollTop = 0;
  const pre = card.querySelector('.skill-md-pre');
  if (pre && !card._mdLoaded) {
    pre.textContent = 'Loading…';
    try {
      const markdown = await _fetchSkillMarkdown(name);
      pre.textContent = markdown || '(empty)';
      card._mdLoaded = true;
    } catch {
      pre.textContent = 'Failed to load SKILL.md';
    }
  }
}

// Swap the read-only <pre> for an editable <textarea> (and back). The
// Edit button toggles; a Save button commits via the markdown endpoint.
async function _toggleSkillEdit(card, name) {
  if (card.dataset.readOnly === '1') return;
  const preview = card.querySelector('.skill-card-preview');
  if (!preview) return;
  const existing = preview.querySelector('.skill-md-editor');
  if (existing) {
    // Already editing — treat Edit as Save.
    return _saveSkillEdit(card, name);
  }
  const pre = preview.querySelector('.skill-md-pre');
  let markdown;
  try {
    markdown = await _fetchSkillMarkdown(name);
  } catch (error) {
    uiModule.showError('Cannot edit SKILL.md: ' + error.message);
    return;
  }
  if (!card.isConnected || !card.classList.contains('doclib-card-expanded') || preview.querySelector('.skill-md-editor')) return;
  const ta = document.createElement('textarea');
  ta.className = 'skill-md-editor';
  ta.spellcheck = false;
  ta.value = markdown;
  ta.addEventListener('click', (e) => e.stopPropagation());
  if (pre) pre.style.display = 'none';
  preview.prepend(ta);
  ta.focus();
  ta.setAttribute('aria-label', 'Edit instructions for ' + name);
  const edit = preview.querySelector('[data-act="edit"]');
  const label = edit.innerHTML;
  edit.textContent = 'Save';
  const cancel = document.createElement('button');
  cancel.className = edit.className;
  cancel.dataset.act = 'cancel';
  cancel.textContent = 'Cancel';
  cancel.onclick = () => {
    if (ta.readOnly) return;
    ta.remove();
    cancel.remove();
    edit.innerHTML = label;
    pre.style.removeProperty('display');
    edit.focus();
  };
  edit.before(cancel);
}

async function _saveSkillEdit(card, name) {
  const preview = card.querySelector('.skill-card-preview');
  const ta = preview?.querySelector('.skill-md-editor');
  if (!ta || ta.readOnly) return;
  ta.readOnly = true;
  try {
    const res = await fetch(`${API}/api/skills/${encodeURIComponent(name)}/markdown`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ markdown: ta.value }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    _mdCache.delete(name);
    uiModule.showToast('Saved');
    await _refreshSkillsAfterWrite();  // re-render (frontmatter changes like name/status may have changed)
  } catch (e) {
    uiModule.showError('Save failed: ' + e.message);
  } finally {
    ta.readOnly = false;
  }
}

async function _deleteSkillFile(name) {
  const res = await fetch(`${API}/api/skills/${encodeURIComponent(name)}`, { method: 'DELETE' });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  _mdCache.delete(name);
}

async function _deleteSkill(name, card = null) {
  if (card && card.dataset.readOnly === '1') return;
  if (!(await uiModule.styledConfirm(`Delete skill "${name}"? This removes the SKILL.md.`, { confirmText: 'Delete', danger: true }))) return;
  card ??= _findSkillCard(name);
  try {
    await _deleteSkillFile(name);
    if (card) {
      clearTimeout(card._testPoll);
      _collapseSkillCardEl(card);
      _setCardRunning(card, false);
      card.classList.add('doclib-card-deleting');
      card.addEventListener('transitionend', () => card.remove(), { once: true });
      setTimeout(() => { if (card.parentElement) card.remove(); }, 400);
    }
    await _refreshSkillsAfterWrite();
    uiModule.showToast('Skill deleted');
  } catch (e) { uiModule.showError('Delete failed: ' + e.message); }
}

async function _setSkillStatus(name, status) {
  try {
    const res = await fetch(`${API}/api/skills/${encodeURIComponent(name)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    _resetSkillFilters();
    _pendingFocusSkill = name;
    await _refreshSkillsAfterWrite();
    uiModule.showToast(status === 'published' ? 'Skill published' : 'Skill moved to draft');
  } catch (e) { uiModule.showError('Update failed: ' + e.message); }
}

// ---- Test a skill (sandbox agent run + AI eval) ----

async function _fetchTestStatus(name) {
  try {
    const r = await fetch(`${API}/api/skills/${encodeURIComponent(name)}/test-status`);
    if (r.status === 404) return { status: 'none' };
    return r.ok ? await r.json() : null;
  } catch { return null; }
}

function _renderTestLog(logEl, verdictEl, job, card, name) {
  if (!logEl) return;
  logEl.innerHTML = '';
  const add = (txt, cls) => { const d = document.createElement('div'); if (cls) d.className = cls; d.textContent = txt; logEl.appendChild(d); };
  for (const ev of (job.log || [])) {
    if (ev.type === 'skill_test_start') { add('Task: ' + ev.task, 'skill-test-task'); add('Model: ' + ev.model, 'skill-test-meta'); }
    else if (ev.type === 'agent_step') add('— round ' + ev.round + ' —', 'skill-test-round');
    else if (ev.type === 'tool_start') add('▸ ' + ev.tool + '  ' + String(ev.command || '').slice(0, 200), 'skill-test-tool');
    else if (ev.type === 'tool_output') add(String(ev.output || '').slice(0, 500), 'skill-test-out');
    else if (ev.type === 'say') add(ev.text || '', 'skill-test-say');
    else if (ev.type === 'evaluating') add('Evaluating run…', 'skill-test-meta');
    else if (ev.type === 'error') add('Error: ' + (ev.error || 'run failed'), 'skill-test-err');
  }
  if (job.status === 'running') add('…running (you can close this — it keeps going)', 'skill-test-meta');
  logEl.scrollTop = logEl.scrollHeight;
  if (job.status === 'done' && job.verdict) _renderTestVerdict(verdictEl, job.verdict, card, name);
  else if (verdictEl) verdictEl.innerHTML = '';
}

// `force` = start a fresh run even if a finished result already exists (Retry).
async function _testSkill(card, name, force = false) {
  if (!card.classList.contains('doclib-card-expanded')) await _expandSkillCard(card, name);
  const preview = card.querySelector('.skill-card-preview');
  if (!preview) return;
  preview.innerHTML =
    '<div class="skill-test"><div class="skill-test-log"></div>' +
    '<div class="skill-test-verdict"></div></div>';
  const logEl = preview.querySelector('.skill-test-log');
  const verdictEl = preview.querySelector('.skill-test-verdict');
  clearTimeout(card._testPoll);

  // Attach to an existing job unless forcing a fresh run.
  let job = force ? { status: 'none' } : await _fetchTestStatus(name);

  if (!logEl.isConnected) return;
  if (!job) {
    logEl.textContent = 'Could not check the test status. Try Test again.';
    return;
  }
  if (job.status === 'none') {
    logEl.innerHTML = '<div class="skill-test-meta">Starting test…</div>';
    let model = '', endpoint_url = '';
    try {
      const sm = window.sessionModule;
      model = (sm && sm.getCurrentModel && sm.getCurrentModel()) || '';
      endpoint_url = (sm && sm.getCurrentEndpointUrl && sm.getCurrentEndpointUrl()) || '';
    } catch (_) {}
    try {
      const res = await fetch(`${API}/api/skills/${encodeURIComponent(name)}/test`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model, endpoint_url }),
      });
      if (!res.ok) { logEl.innerHTML = '<div class="skill-test-err">Test failed: HTTP ' + res.status + '</div>'; return; }
    } catch (e) {
      logEl.textContent = 'Test failed: ' + e.message;
      return;
    }
    job = await _fetchTestStatus(name);
  }

  async function poll() {
    if (!logEl.isConnected) return;
    const next = await _fetchTestStatus(name);
    showStatus(next);
  }

  function showStatus(status) {
    if (!logEl.isConnected) return;
    if (status) _renderTestLog(logEl, verdictEl, status, card, name);
    else logEl.textContent = 'Waiting for test status…';
    const running = !status || status.status === 'running';
    _setCardRunning(card, running);
    if (running) card._testPoll = setTimeout(poll, 1300);
  }

  showStatus(job);
}

// Show/hide the app-wide whirlpool spinner next to the skill name while a test
// is in flight. Works on the collapsed header too, since we inject a real DOM
// element rather than a CSS pseudo on a class.
function _setCardRunning(card, on) {
  if (!card) return;
  card.classList.toggle('skill-test-running', !!on);
  if (on) {
    if (card._testSpinner) return;
    const nameEl = card.querySelector('.skill-card-name');
    if (!nameEl) return;
    const wp = spinnerModule.createWhirlpool(12);
    wp.element.style.cssText = 'display:inline-flex;width:12px;height:12px;margin:0 0 0 7px;vertical-align:middle;flex-shrink:0;';
    // Append INSIDE the <code> name (inline-flow), not after it. The textcol
    // is a flex column, so a sibling-after lands on its own line — putting
    // the spinner inside the inline code keeps it on the title row.
    nameEl.appendChild(wp.element);
    card._testSpinner = wp;
  } else if (card._testSpinner) {
    try { card._testSpinner.destroy(); } catch (_) {}
    if (card._testSpinner.element && card._testSpinner.element.parentElement) {
      card._testSpinner.element.remove();
    }
    card._testSpinner = null;
  }
}

// Reflect a test/audit verdict on the (possibly collapsed) card header without
// a full reload: the glowing audit dot, the confidence %, and the pass check.
// Works whether the card is expanded or folded so a test that finishes after
// you collapse still updates the card.
function _applyVerdictToHeader(card, verdict) {
  if (!card || !verdict) return;
  const header = card.querySelector('.skill-card-header');
  if (header) {
    header.querySelectorAll('.skill-audit-dot').forEach(n => n.remove());
  }
  const newConf = { pass: 95, needs_work: 60, fail: 40 }[verdict];
  const statsEl = card.querySelector('.skill-stats');
  if (statsEl && newConf != null) {
    const confEl = statsEl.querySelector('.skill-conf');
    if (confEl) { confEl.textContent = newConf + '%'; confEl.style.color = _confColor(newConf); }
  }
  // Fold the verdict into the status (draft / published) pill — colour the
  // pill itself and append a tiny check/warn/cross glyph so the audit result
  // lives next to the label instead of dangling in the stats row.
  const pill = card.querySelector('.skill-status-pill');
  if (pill) {
    // Inline glyphs for the per-verdict pill — appear next to the "checked"
    // label so the verdict reads as a real badge.
    const ICON = {
      pass: '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:3px;"><polyline points="20 6 9 17 4 12"/></svg>',
      needs_work: '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:3px;"><line x1="12" y1="8" x2="12" y2="13"/><line x1="12" y1="17" x2="12" y2="17"/></svg>',
      inconclusive: '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:3px;"><line x1="12" y1="8" x2="12" y2="13"/><line x1="12" y1="17" x2="12" y2="17"/></svg>',
      fail: '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:3px;"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
    }[verdict];
    // Wash the pill's bg + tint the text so a glance at the badge tells you
    // pass/needs-work/fail without expanding the card.
    const tint = {
      pass:       { bg: 'color-mix(in srgb, var(--color-success, #4ade80) 30%, transparent)', fg: 'var(--color-success, #4ade80)' },
      needs_work: { bg: 'color-mix(in srgb, var(--color-warning, #f0ad4e) 30%, transparent)', fg: 'var(--color-warning, #f0ad4e)' },
      inconclusive: { bg: 'color-mix(in srgb, var(--color-warning, #f0ad4e) 30%, transparent)', fg: 'var(--color-warning, #f0ad4e)' },
      fail:       { bg: 'color-mix(in srgb, var(--color-danger, #e06c75) 30%, transparent)',  fg: 'var(--color-danger, #e06c75)' },
    }[verdict];
    // The status pill (draft / published) keeps its own colours now — the
    // verdict lives in a separate "checked" pill that's inserted next to it.
    // Remove any prior audit glyph (was previously inserted inside the pill;
    // now scrub both the in-pill and sibling locations on every refresh).
    pill.querySelectorAll('.skill-pill-verdict').forEach(n => n.remove());
    if (pill.parentElement) {
      pill.parentElement.querySelectorAll(':scope > .skill-pill-verdict').forEach(n => n.remove());
    }
    if (ICON) {
      // Full "checked" pill badge — sits LEFT of the draft/published pill,
      // styled like the other memory-cat-badges so it reads as a real chip.
      const span = document.createElement('span');
      span.className = 'memory-cat-badge skill-pill-verdict';
      span.title = 'Audited: ' + verdict.replace(/_/g, ' ');
      span.innerHTML = ICON + '<span>checked</span>';
      if (tint) {
        span.style.background = tint.bg;
        span.style.color = tint.fg;
      }
      if (pill.parentElement) {
        pill.parentElement.insertBefore(span, pill);
      } else {
        pill.insertAdjacentElement('beforebegin', span);
      }
    }
  }
  // Old free-floating .skill-verified check (next to confidence %) is no
  // longer added — the pill carries the verdict glyph now. Remove a stale
  // one in case the card was rendered by an earlier build.
  card.querySelectorAll('.skill-verified').forEach(n => n.remove());
}

function _renderTestVerdict(el, v, card, name) {
  if (!el) return;
  const verdict = (v && v.verdict) || 'unknown';
  const cls = { pass: 'ok', needs_work: 'warn', fail: 'bad', inconclusive: 'unknown' }[verdict] || 'unknown';
  const label = { pass: 'PASS', needs_work: 'NEEDS WORK', fail: 'FAIL', inconclusive: 'INCONCLUSIVE', unknown: 'UNCLEAR' }[verdict] || 'UNCLEAR';
  const conf = v && typeof v.confidence === 'number' ? Math.round(v.confidence * 100) + '%' : '';
  const issues = Array.isArray(v && v.issues) ? v.issues : [];
  // Reflect the skill's current state: if it's already published, the button
  // confirms "Approved" (click to unpublish) rather than offering to approve.
  const isPub = card && card.dataset && card.dataset.skillStatus === 'published';
  const approveLabel = isPub ? 'Approved' : 'Approve';
  const approveCls = 'skill-eval-approve' + (isPub ? ' is-approved' : (verdict === 'pass' ? ' suggested' : ''));
  const approveTitle = isPub ? 'Already approved — click to unpublish' : 'Publish — appears in the skills index';
  el.innerHTML =
    '<div class="skill-eval-head"><span class="skill-eval-badge skill-eval-' + cls + '">' + label + (conf ? ' · ' + conf : '') + '</span>' +
    '<span class="skill-eval-summary">' + esc((v && v.summary) || '') + '</span></div>' +
    (issues.length ? '<ul class="skill-eval-issues">' + issues.map(i => '<li>' + esc(i) + '</li>').join('') + '</ul>' : '') +
    '<div class="doclib-card-expanded-actions skill-eval-actions-wrap">' +
      '<button class="doclib-card-text-btn doclib-card-action-btn ' + approveCls + '" data-act="approve" title="' + approveTitle + '">' + approveLabel + '</button>' +
      '<div class="doclib-action-group"><div class="doclib-action-btn-row">' +
        '<button class="doclib-card-text-btn doclib-card-action-btn" data-act="retry" title="Run the test again">Retry</button>' +
        '<button class="doclib-card-text-btn doclib-card-action-btn" data-act="copy" title="Copy the run output + verdict">Copy</button>' +
        '<button class="doclib-card-text-btn doclib-card-action-btn" data-act="edit">Edit</button>' +
        '<button class="doclib-card-text-btn doclib-card-action-btn doclib-card-text-btn-danger" data-act="del"><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:3px;"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>Delete</button>' +
      '</div></div>' +
    '</div>';
  _applyVerdictToHeader(card, verdict);
  el.querySelector('[data-act="approve"]')?.addEventListener('click', async (e) => {
    e.stopPropagation();
    const nowPub = card.dataset.skillStatus === 'published';
    await _setSkillStatus(name, nowPub ? 'draft' : 'published');
    // _setSkillStatus reloads the list, but if this card survives, relabel it.
  });
  el.querySelector('[data-act="del"]')?.addEventListener('click', (e) => { e.stopPropagation(); _deleteSkill(name, card); });
  el.querySelector('[data-act="edit"]')?.addEventListener('click', (e) => { e.stopPropagation(); _toggleSkillEdit(card, name); });
  el.querySelector('[data-act="retry"]')?.addEventListener('click', (e) => { e.stopPropagation(); _testSkill(card, name, true); });
  el.querySelector('[data-act="copy"]')?.addEventListener('click', (e) => {
    e.stopPropagation();
    const logEl = card.querySelector('.skill-test-log');
    const issuesTxt = issues.length ? '\nIssues:\n- ' + issues.join('\n- ') : '';
    const text = (logEl ? logEl.innerText.trim() + '\n\n' : '') +
      '=== Eval: ' + label + (conf ? ' (' + conf + ')' : '') + ' ===\n' + ((v && v.summary) || '') + issuesTxt;
    // Shared helper falls back to execCommand on plain HTTP (navigator.clipboard
    // is unavailable in non-secure contexts, which is why the raw call failed).
    uiModule.copyToClipboard(text);
  });
}

// ---- Audit all skills (autonomous: test → fix → retry → teacher → flag) ----

let _auditPoll = null;
let _auditStarting = false;
let _auditSeenResults = 0;

function _confirmAuditSkills(label) {
  return new Promise(resolve => {
    let overlay = document.getElementById('skills-audit-confirm-overlay');
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.id = 'skills-audit-confirm-overlay';
      overlay.className = 'modal';
      overlay.innerHTML =
        '<div class="modal-content styled-confirm-box">' +
          '<div class="modal-header"><h4>Audit Skills</h4></div>' +
          '<div class="modal-body">' +
            '<p id="skills-audit-confirm-msg"></p>' +
            '<label class="memory-bulk-check-all" style="margin-top:10px;display:inline-flex;align-items:center;gap:7px;">' +
              '<input type="checkbox" id="skills-audit-skip-audited" checked />' +
              '<span>Skip already audited</span>' +
            '</label>' +
          '</div>' +
          '<div class="modal-footer">' +
            '<button id="skills-audit-confirm-cancel" class="confirm-btn confirm-btn-secondary">Cancel</button>' +
            '<button id="skills-audit-confirm-ok" class="confirm-btn confirm-btn-primary">Audit</button>' +
          '</div>' +
        '</div>';
      document.body.appendChild(overlay);
    }

    const msg = overlay.querySelector('#skills-audit-confirm-msg');
    const skip = overlay.querySelector('#skills-audit-skip-audited');
    const okBtn = overlay.querySelector('#skills-audit-confirm-ok');
    const cancelBtn = overlay.querySelector('#skills-audit-confirm-cancel');
    msg.textContent = `Audit ${label}? Each is tested from top to bottom, then published or moved to draft using your auto-approve confidence threshold.`;
    skip.checked = true;
    overlay.classList.remove('hidden');
    overlay.style.display = '';

    function cleanup(result) {
      overlay.classList.add('hidden');
      overlay.style.display = 'none';
      okBtn.removeEventListener('click', onOk);
      cancelBtn.removeEventListener('click', onCancel);
      overlay.removeEventListener('click', onBackdrop);
      document.removeEventListener('keydown', onKey);
      resolve(result);
    }
    function onOk() { cleanup({ ok: true, skipAudited: !!skip.checked }); }
    function onCancel() { cleanup({ ok: false, skipAudited: false }); }
    function onBackdrop(e) { if (e.target === overlay) onCancel(); }
    function onKey(e) {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        cleanup({ ok: false, skipAudited: false });
      }
    }

    okBtn.addEventListener('click', onOk);
    cancelBtn.addEventListener('click', onCancel);
    overlay.addEventListener('click', onBackdrop);
    document.addEventListener('keydown', onKey);
    okBtn.focus();
  });
}

async function _auditAllSkills(opts = {}) {
  if (_auditStarting || _auditPoll) return;
  _auditStarting = true;
  try {
    await _startOrResumeAudit(opts);
  } finally {
    _auditStarting = false;
  }
}

async function _startOrResumeAudit(opts) {
  const panel = document.getElementById('skills-audit-panel');
  if (!panel) return;
  // If a run is already going, just (re)attach to it.
  let st = await _fetchAuditStatus();
  if (!st) { uiModule.showError('Could not check audit status. Try again.'); return; }
  if (st.status !== 'running') {
    const explicitNames = Array.isArray(opts.names) ? opts.names.filter(Boolean) : null;
    const visibleNames = _getFilteredSkills()
      .map(sk => sk.name || sk.id)
      .filter(Boolean);
    const names = explicitNames || visibleNames;
    const label = explicitNames
      ? `${names.length} selected ${names.length === 1 ? 'skill' : 'skills'}`
      : `${names.length} visible ${names.length === 1 ? 'skill' : 'skills'}`;
    if (!names.length) {
      uiModule.showToast(explicitNames ? 'No selected skills to audit' : 'No visible skills to audit');
      return;
    }
    const confirmed = await _confirmAuditSkills(label);
    if (!confirmed.ok) return;
    try {
      const r = await fetch(`${API}/api/skills/audit-all`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ scope: explicitNames ? 'selected' : 'all', names, skip_audited: confirmed.skipAudited }),
      });
      if (!r.ok) { uiModule.showError('Audit failed to start (HTTP ' + r.status + ')'); return; }
      st = await _fetchAuditStatus() || { status: 'running' };
    } catch (e) { uiModule.showError('Audit failed: ' + (e.message || e)); return; }
    _auditSeenResults = 0;
  }
  _monitorAudit(st);
}

function _monitorAudit(st) {
  const panel = document.getElementById('skills-audit-panel');
  if (!panel) return;
  panel.classList.remove('hidden');
  _auditSeenResults = Math.min(_auditSeenResults, (st.results || []).length);

  function update(status) {
    if (status) {
      _renderAuditPanel(panel, status);
      _applyAuditResults(status);
      _highlightAuditCard(status.status === 'running' ? status.current : null);
    }
    if (!status || status.status === 'running') {
      _auditPoll = setTimeout(async () => update(await _fetchAuditStatus()), 1500);
    } else {
      if (_auditPoll) _refreshSkillsAfterWrite();
      _auditPoll = null;
    }
  }
  update(st);
}

function _findSkillCard(name) {
  if (!name) return null;
  return document.querySelector(`.skill-card[data-skill-name="${CSS.escape(name)}"]`);
}

function _mergeSkillState(state) {
  if (!state || !state.name) return;
  const idx = skills.findIndex(s => (s.name || s.id) === state.name);
  if (idx >= 0) {
    skills[idx] = { ...skills[idx], ...state };
    duplicateGroups = null;
  }
}

function _applySkillStateToHeader(card, state, fallbackVerdict) {
  if (!card) return;
  const verdict = state?.audit_verdict || fallbackVerdict;
  if (verdict) _applyVerdictToHeader(card, verdict);
  if (state && typeof state.confidence === 'number') {
    const conf = Math.round(state.confidence * 100);
    const confEl = card.querySelector('.skill-conf');
    if (confEl) { confEl.textContent = conf + '%'; confEl.style.color = _confColor(conf); }
  }
  if (state?.status) {
    if (card.dataset.skillStatus !== state.status) refreshAvailability();
    card.dataset.skillStatus = state.status;
    const publish = card.querySelector('[data-act="publish"]');
    if (publish) _updatePublishButton(publish, state.status === 'published');
    const oldPill = card.querySelector('.skill-status-pill');
    if (oldPill) {
      const wrap = document.createElement('span');
      wrap.innerHTML = _statusPill(state);
      const next = wrap.firstElementChild;
      if (next) oldPill.replaceWith(next);
    }
  }
  const right = card.querySelector('.skill-card-right');
  if (right && state) {
    right.querySelectorAll('.skill-model-pill, .skill-necessity-pill').forEach(n => n.remove());
    const stats = right.querySelector('.skill-stats');
    const wrap = document.createElement('span');
    wrap.innerHTML = _auditModelPills(state) + _necessityPill(state);
    [...wrap.children].forEach(p => {
      if (stats) right.insertBefore(p, stats);
      else right.appendChild(p);
    });
  }
}

function _applyAuditResults(st) {
  const results = st && Array.isArray(st.results) ? st.results : [];
  if (!results.length) return;
  for (const r of results.slice(_auditSeenResults)) {
    const name = r && r.skill;
    if (!name) continue;
    _mdCache.delete(name);
    const state = r.skill_state || null;
    _mergeSkillState(state);
    const verdict = state?.audit_verdict || r.verdict?.verdict || (r.result === 'flagged' ? 'fail' : null);
    _applySkillStateToHeader(_findSkillCard(name), state, verdict);
  }
  _auditSeenResults = results.length;
}

// Make the card currently being audited glow, so it's obvious which one the
// "Audit now" run is processing. Pass null to clear all highlights.
function _highlightAuditCard(name) {
  const active = document.querySelector('.skill-card.skill-audit-active');
  if (active && active.dataset.skillName === name) return;
  document.querySelectorAll('.skill-card.skill-audit-active')
    .forEach(c => { c.classList.remove('skill-audit-active'); _setCardRunning(c, false); });
  if (!name) return;
  const card = _findSkillCard(name);
  if (card) {
    card.classList.add('skill-audit-active');
    _setCardRunning(card, true);
    card.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }
}

async function _fetchAuditStatus() {
  try {
    const r = await fetch(`${API}/api/skills/audit-all/status`);
    if (r.status === 404) return { status: 'none' };
    return r.ok ? await r.json() : null;
  } catch { return null; }
}

function _renderAuditPanel(panel, st) {
  panel._auditSpinner?.destroy();
  panel._auditSpinner = null;
  if (st.status === 'none') { panel.classList.add('hidden'); panel.innerHTML = ''; return; }
  const done = Number(st.done) || 0, total = Number(st.total) || 0;
  const pct = total ? Math.round((done / total) * 100) : 0;
  const counts = {};
  for (const r of (st.results || [])) counts[r.result] = (counts[r.result] || 0) + 1;
  const summary = Object.entries(counts).map(([k, v]) => v + ' ' + k.replace(/_/g, ' ')).join(' · ');
  const running = st.status === 'running';
  const cancelled = st.status === 'cancelled';
  const head = running
    ? `Auditing ${done}/${total}${st.current ? ' — ' + esc(st.current) : ''}`
    : cancelled
      ? `Audit cancelled — ${done}/${total}`
    : `Audit complete — ${total} skill${total === 1 ? '' : 's'}`;
  panel.innerHTML =
    '<div class="skills-audit-head">' +
      '<span class="skills-audit-title-wrap" style="display:inline-flex;align-items:center;gap:8px;">' +
        '<span class="skills-audit-title">' + head + '</span>' +
      '</span>' +
      (running
        ? '<button class="memory-toolbar-btn" data-act="audit-cancel">Cancel</button>'
        : '<button class="memory-toolbar-btn" data-act="audit-close">Close</button>') +
    '</div>' +
    '<div class="skills-audit-bar"><div class="skills-audit-fill" style="width:' + pct + '%"></div></div>' +
    (summary ? '<div class="skills-audit-summary">' + esc(summary) + (st.teacher ? ' · teacher: ' + esc(st.teacher) : '') + '</div>' : '') +
    '<div class="skills-audit-log">' + (st.log || []).slice(-40).map(l => '<div>' + esc(l) + '</div>').join('') + '</div>';
  // Whirlpool sits next to the title while the audit is actually running.
  if (running) {
    const titleWrap = panel.querySelector('.skills-audit-title-wrap');
    if (titleWrap) {
      const wp = spinnerModule.createWhirlpool(12);
      wp.element.style.cssText = 'display:inline-flex;width:12px;height:12px;margin:0;vertical-align:middle;flex-shrink:0;';
      titleWrap.appendChild(wp.element);
      panel._auditSpinner = wp;
    }
  }
  const cancel = panel.querySelector('[data-act="audit-cancel"]');
  if (cancel) cancel.addEventListener('click', async (e) => {
    e.stopPropagation();
    cancel.disabled = true;
    cancel.textContent = 'Cancelling...';
    try {
      const res = await fetch(`${API}/api/skills/audit-all/cancel`, { method: 'POST', credentials: 'same-origin' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      // The active poll owns the panel and will render the terminal state.
    } catch (error) {
      uiModule.showError('Cancel failed: ' + error.message);
      cancel.disabled = false;
      cancel.textContent = 'Cancel';
    }
  });
  const close = panel.querySelector('[data-act="audit-close"]');
  if (close) close.addEventListener('click', () => { panel.classList.add('hidden'); panel.innerHTML = ''; });
  const logEl = panel.querySelector('.skills-audit-log');
  if (logEl) logEl.scrollTop = logEl.scrollHeight;
}

// ---- Select mode / bulk actions ----

const _SKILLS_SELECT_BTN_DOT_SVG = '<svg class="memory-select-btn-icon" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:3px;"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="3" fill="currentColor" stroke="none"/></svg>';
const _SKILLS_SELECT_BTN_X_SVG = '<svg class="memory-select-btn-icon" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" style="vertical-align:-2px;margin-right:3px;"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';

function _enterSelectMode() {
  _selectMode = true;
  _selectedNames.clear();
  const bar = document.getElementById('skills-bulk-bar');
  const btn = document.getElementById('skills-select-btn');
  if (bar) bar.classList.remove('hidden');
  if (btn) { btn.classList.add('active'); btn.innerHTML = _SKILLS_SELECT_BTN_X_SVG + 'Cancel'; }
  _updateBulkBar();
  renderSkillsList();
}

function _exitSelectMode() {
  _selectMode = false;
  _selectedNames.clear();
  const bar = document.getElementById('skills-bulk-bar');
  const btn = document.getElementById('skills-select-btn');
  const all = document.getElementById('skills-select-all');
  if (bar) bar.classList.add('hidden');
  if (btn) { btn.classList.remove('active'); btn.innerHTML = _SKILLS_SELECT_BTN_DOT_SVG + 'Select'; }
  if (all) all.checked = false;
  renderSkillsList();
}

function _updateBulkBar() {
  const countEl = document.getElementById('skills-selected-count');
  const delBtn = document.getElementById('skills-bulk-delete');
  const delNonPassingBtn = document.getElementById('skills-bulk-delete-nonpassing');
  const pubBtn = document.getElementById('skills-bulk-publish');
  const auditBtn = document.getElementById('skills-bulk-audit');
  if (countEl) countEl.textContent = `${_selectedNames.size} Selected`;
  if (delBtn) delBtn.disabled = _selectedNames.size === 0;
  if (auditBtn) auditBtn.disabled = _selectedNames.size === 0;
  if (delNonPassingBtn) {
    const count = _selectedNonPassingSkills().length;
    delNonPassingBtn.disabled = count === 0;
    delNonPassingBtn.title = count
      ? `Delete ${count} selected non-passing ${count === 1 ? 'skill' : 'skills'}`
      : 'No selected non-passing skills';
  }
  // Approve is only meaningful when at least one selected skill is still a draft.
  const anyDraft = skills.some(sk =>
    !(sk.read_only || sk.source === 'external')
    && _selectedNames.has(sk.name || sk.id)
    && sk.status !== 'published'
  );
  if (pubBtn) pubBtn.disabled = !anyDraft;
}

function _toggleSelectAll() {
  const all = document.getElementById('skills-select-all');
  if (!all) return;
  const visible = _getFilteredSkills()
    .filter(sk => !(sk.read_only || sk.source === 'external'))
    .map(s => s.name || s.id);
  if (all.checked) visible.forEach(n => _selectedNames.add(n));
  else visible.forEach(n => _selectedNames.delete(n));
  _updateBulkBar();
  renderSkillsList();
}

async function _bulkDelete() {
  if (!_selectedNames.size) return;
  const names = [..._selectedNames];
  const n = names.length;
  const ok = await uiModule.styledConfirm(
    `Delete ${n} ${n === 1 ? 'skill' : 'skills'}? This removes their SKILL.md files.`,
    { confirmText: 'Delete', danger: true }
  );
  if (!ok) return;
  await _deleteSelectedSkills(names);
}

async function _loadSkillApprovalThreshold() {
  try {
    const res = await fetch(`${API}/api/prefs`, { credentials: 'same-origin' });
    if (!res.ok) return;
    const prefs = await res.json();
    const raw = prefs.skill_min_confidence ?? prefs.skill_autosave_min_confidence;
    const val = Number(raw);
    if (Number.isFinite(val)) _skillApprovalThreshold = Math.max(0, Math.min(1, val));
    if (_selectMode) _updateBulkBar();
  } catch {}
}

function _selectedNonPassingSkills() {
  return skills.filter(sk => {
    const name = sk.name || sk.id;
    if (sk.read_only || sk.source === 'external') return false;
    if (!_selectedNames.has(name) || sk._duplicateKeep) return false;
    const conf = Number(sk.confidence || 0);
    const necessity = _necessityKind(sk);
    if (necessity === 'duplicate' || necessity === 'trivial' || necessity === 'irrelevant') return true;
    if ((sk.audit_verdict || '') !== 'pass') return true;
    return conf < _skillApprovalThreshold;
  });
}

async function _bulkDeleteNonPassing() {
  const targets = _selectedNonPassingSkills();
  if (!targets.length) {
    uiModule.showToast('No selected non-passing skills');
    return;
  }
  const thresholdPct = Math.round(_skillApprovalThreshold * 100);
  const names = targets.map(sk => sk.name || sk.id).filter(Boolean);
  const ok = await uiModule.styledConfirm(
    `Delete ${names.length} selected non-passing ${names.length === 1 ? 'skill' : 'skills'}? This removes duplicates, generic/irrelevant skills, failed audits, and anything below ${thresholdPct}%.`,
    { confirmText: 'Delete non passing', danger: true }
  );
  if (!ok) return;
  await _deleteSelectedSkills(names, ' non-passing');
}

async function _deleteSelectedSkills(names, label = '') {
  let deleted = 0;
  for (const name of names) {
    try {
      await _deleteSkillFile(name);
      deleted++;
      _selectedNames.delete(name);
      _findSkillCard(name)?.classList.add('doclib-card-deleting');
    } catch {
      // Keep failed items selected for retry.
    }
  }
  if (deleted) await new Promise(resolve => setTimeout(resolve, 320));
  if (!_selectedNames.size) _exitSelectMode();
  else _updateBulkBar();
  await _refreshSkillsAfterWrite();
  const failed = names.length - deleted;
  const message = `Deleted ${deleted}${label}`;
  if (failed) uiModule.showError(`${message}. Failed to delete ${failed}.`);
  else uiModule.showToast(message);
}

async function _bulkApprove() {
  if (!_selectedNames.size) return;
  const drafts = skills.filter(sk => _selectedNames.has(sk.name || sk.id) && sk.status !== 'published');
  let published = 0;
  for (const sk of drafts) {
    const name = sk.name || sk.id;
    try {
      const res = await fetch(`${API}/api/skills/${encodeURIComponent(name)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status: 'published' }),
      });
      if (res.ok) {
        published++;
        _selectedNames.delete(name);
      }
    } catch {}
  }
  const failed = drafts.length - published;
  if (!failed) _exitSelectMode();
  await _refreshSkillsAfterWrite();
  if (failed) {
    _updateBulkBar();
    uiModule.showError(`Published ${published}. Failed to publish ${failed}.`);
  } else uiModule.showToast(`Published ${published}`);
}

async function _bulkAudit() {
  if (!_selectedNames.size) return;
  const selected = new Set(_selectedNames);
  const ordered = _getFilteredSkills()
    .map(sk => sk.name || sk.id)
    .filter(n => selected.has(n));
  _exitSelectMode();
  await _auditAllSkills({ names: ordered });
}

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('overflow-skills-btn')?.addEventListener('click', () => openSkillPicker());
  bindSkillForm(async name => {
    if (_loadPromise) await _loadPromise;
    _pendingFocusSkill = name;
    _resetSkillFilters();
    loaded = false;
    document.querySelector('[data-memory-tab="skills"]').click();
    await loadSkills();
  });
  document.addEventListener('zephyrus:skill-catalog', event => {
    availableNames = new Set(event.detail.map(skill => skill.name));
    document.querySelectorAll('#skills-list .skill-use').forEach(button => {
      button.hidden = !availableNames.has(button.dataset.name);
    });
  });
  document.getElementById('skills-search')?.addEventListener('input', renderSkillsList);
  document.getElementById('skills-sort')?.addEventListener('change', (e) => {
    // Dropdown holds two optgroups: Sort (sort:<key>) and Filter (filter:<key>).
    // Picking a sort option leaves the filter alone, and vice-versa.
    const v = e.target.value || '';
    if (v.startsWith('sort:')) {
      _skillsSort = v.slice(5);
    } else if (v.startsWith('filter:')) {
      const f = v.slice(7);
      if (f === 'all') { _showDraftsOnly = false; _showPublishedOnly = false; _confMax = null; }
      else if (f === 'drafts') { _showDraftsOnly = true; _showPublishedOnly = false; _confMax = null; }
      else if (f === 'published') { _showPublishedOnly = true; _showDraftsOnly = false; _confMax = null; }
      else if (f.startsWith('conf')) { _showDraftsOnly = false; _showPublishedOnly = false; _confMax = parseInt(f.slice(4), 10) || null; }
    }
    renderSkillsList();
  });
  document.getElementById('skills-select-btn')?.addEventListener('click', () => {
    if (_selectMode) _exitSelectMode(); else _enterSelectMode();
  });
  document.getElementById('skills-audit-btn')?.addEventListener('click', _auditAllSkills);
  document.getElementById('skills-select-all')?.addEventListener('change', _toggleSelectAll);
  document.getElementById('skills-bulk-cancel')?.addEventListener('click', _exitSelectMode);
  document.getElementById('skills-bulk-audit')?.addEventListener('click', _bulkAudit);
  document.getElementById('skills-bulk-delete')?.addEventListener('click', _bulkDelete);
  document.getElementById('skills-bulk-delete-nonpassing')?.addEventListener('click', _bulkDeleteNonPassing);
  document.getElementById('skills-bulk-publish')?.addEventListener('click', _bulkApprove);
});

export default { loadSkills, openSkill };
