import { getPendingInfo, openPicker } from './fileHandler.js';

const shapes = {
  file: '<path d="M5 3h9l5 5v13H5zM14 3v6h5"/>',
  mcp: '<circle cx="6" cy="6" r="3"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="18" r="3"/><path d="m8 8 8 8m0-8-8 8"/>',
  skill: '<path d="M3 5q5-2 9 1 4-3 9-1v15q-5-2-9 0-4-2-9 0zM12 6v14"/>',
  job: '<rect x="2" y="4" width="20" height="16" rx="3"/><path d="m6 9 3 3-3 3m6 0h5"/>',
};

function icon(kind) {
  const span = document.createElement('span');
  span.innerHTML = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">' + shapes[kind] + '</svg>';
  return span;
}

// Only rendered chat receipts count. Installed tools and search results are not usage.
function collect(history) {
  const files = [], groups = new Map(), jobs = [];
  const seen = new Set();
  function file(meta, target, src) {
    if (meta.id && seen.has(meta.id)) return;
    if (meta.id) seen.add(meta.id);
    const size = meta.size ? Math.ceil(meta.size / 1024) + ' KB' : '';
    files.push({kind: 'file', name: meta.name || 'Attachment', src, target,
      lines: [[meta.mime, size].filter(Boolean).join(' · '), target ? 'Attached to this conversation' : 'Ready to send'].filter(Boolean)});
  }
  function count(kind, name, action, target) {
    if (typeof name !== 'string' || !name) return;
    const key = kind + ':' + name;
    if (!groups.has(key)) groups.set(key, {kind, name, target, counts: new Map()});
    const calls = groups.get(key).counts;
    calls.set(action, (calls.get(action) || 0) + 1);
  }
  for (const el of history.querySelectorAll('.msg-user, .attach-image-preview, .attach-card, .agent-thread-node')) {
    if (el.chatAttachment) file(el.chatAttachment, el, el.querySelector('img')?.src);
    if (el.chatSkill) count('skill', el.chatSkill, 'Used', el);
    if (el.chatMcp) {
      const {server, tool, failed} = el.chatMcp;
      count('mcp', server, tool.replaceAll('_', ' ') + (failed ? ' (failed)' : ''), el);
    }
    if (el.chatJob) jobs.push({kind: 'job', id: el.chatJob, target: el,
      name: el.querySelector('.agent-thread-preview')?.textContent?.trim() || 'Shell job ' + el.chatJob.slice(0, 8)});
  }
  for (const draft of getPendingInfo()) file(draft, null, draft.previewUrl);
  for (const item of groups.values()) {
    item.lines = [...item.counts].map(([label, n]) => label + (n === 1 ? ' once' : ' ' + n + ' times'));
  }
  return {items: [...files, ...groups.values()], jobs};
}

export function initSources(panel, onChange) {
  const history = document.getElementById('chat-history');
  const strip = document.getElementById('attach-strip');
  const root = document.createElement('section');
  root.className = 'chat-sources';
  panel.append(root);
  let details = false, scheduled, timer, version = 0, previousSession;
  const session = () => window.sessionModule?.getCurrentSessionId?.();

  function control(label, click, cls = '') {
    const el = document.createElement('button');
    el.type = 'button';
    el.className = cls;
    el.textContent = label;
    el.onclick = click;
    return el;
  }
  function showDetails(open, index = 0) {
    details = open;
    panel.classList.toggle('sources-expanded', open);
    render();
    const focus = open ? root.querySelectorAll('.source-row')[index] : root.querySelector('.sources-all');
    focus?.focus({preventScroll:true});
    if (open && index) focus?.scrollIntoView({block:'nearest'});
    else panel.scrollTop = 0;
  }
  function row(item, click) {
    const el = control('', click, 'source-row');
    const label = document.createElement('span');
    label.textContent = item.name;
    el.title = item.name;
    if (item.src) {
      const img = document.createElement('img');
      img.alt = '';
      img.src = item.src;
      el.append(img);
    } else el.append(icon(item.kind));
    el.append(label);
    if (item.kind !== 'file') {
      const tag = document.createElement('small');
      tag.textContent = {skill:'Skill', mcp:'MCP', job:'Running'}[item.kind];
      el.append(tag);
    }
    return el;
  }
  function visit(item) {
    if (!item.target) return document.getElementById('message')?.focus();
    if (item.target.classList.contains('step-folded')) item.target.stepGroup.button.click();
    if (item.kind === 'file' && item.target.dataset.fileId) item.target.click();
    else {
      item.target.scrollIntoView({block:'center'});
      item.target.querySelector('.agent-thread-header')?.focus({preventScroll:true});
    }
  }
  function render() {
    const id = ++version;
    clearTimeout(timer);
    const sid = session();
    if (previousSession !== sid) {
      previousSession = sid;
      details = false;
      panel.classList.remove('sources-expanded');
    }
    const {items, jobs} = collect(history);
    onChange(!!(items.length || jobs.length));
    root.replaceChildren();
    if (panel.hidden) return;
    if (details) root.append(control('‹ Summary', () => showDetails(false), 'sources-back'));
    const heading = document.createElement('div');
    heading.className = 'git-heading';
    heading.textContent = 'Sources';
    const plus = control('+', openPicker, 'sources-add');
    plus.title = 'Attach files to your next message';
    plus.setAttribute('aria-label', plus.title);
    heading.append(plus);
    root.append(heading);
    if (!items.length) {
      const empty = document.createElement('p');
      empty.textContent = 'Files, tools and skills used in this chat appear here.';
      root.append(empty);
    }
    const compact = [...items.filter(i => i.kind === 'file').slice(-2),
      ...items.filter(i => i.kind === 'mcp').slice(0, 2),
      ...items.filter(i => i.kind === 'skill').slice(0, 2)];
    for (const item of details ? items : compact) {
      const entry = row(item, () => details ? visit(item) : showDetails(true, items.indexOf(item)));
      if (details) {
        entry.disabled = !item.target;
        for (const line of item.lines) {
          const info = document.createElement('span');
          info.className = 'source-info';
          info.textContent = line;
          entry.append(info);
        }
      }
      root.append(entry);
    }
    if (items.length && !details) root.append(control('View all', () => showDetails(true), 'sources-all'));
    if (!sid || !jobs.length || details) return;
    async function refreshJobs() {
      if (id !== version || sid !== session() || panel.hidden) return;
      const res = await fetch('/api/chat/' + encodeURIComponent(sid) + '/background-jobs', {cache:'no-store'});
      if (!res.ok) throw new Error('Job status unavailable');
      const states = await res.json();
      if (id !== version || sid !== session() || panel.hidden) return;
      const active = jobs.filter(job => states.some(s => s.id === job.id && s.status === 'running'));
      root.querySelector('section')?.remove();
      if (!active.length) return;
      const section = document.createElement('section');
      const title = document.createElement('div');
      title.className = 'git-heading';
      title.textContent = 'Background processes';
      section.append(title);
      for (const job of active) section.append(row(job, () => visit(job)));
      root.prepend(section);
      timer = setTimeout(poll, 5000);
    }
    function poll() {
      refreshJobs().catch(() => {
        if (id === version) root.querySelector('section')?.remove();
      });
    }
    poll();
  }
  function schedule() {
    if (!scheduled) scheduled = setTimeout(() => { scheduled = 0; render(); }, 16);
  }
  const selector = '.msg-user, .attach-cards, .agent-thread-node';
  new MutationObserver(records => {
    if (records.some(r => r.target.matches?.('.agent-thread-node') ||
        [...r.addedNodes, ...r.removedNodes].some(n => n.matches?.(selector) || n.querySelector?.(selector)))) schedule();
  }).observe(history, {childList:true, subtree:true});
  new MutationObserver(schedule).observe(strip, {childList:true});
  schedule();
  return schedule;
}
