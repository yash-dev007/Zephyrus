import { initSources } from './chatSources.js';
import { getWorkspace, getWorkspaceLabel, openWorkspaceBrowser, setWorkspace, clearWorkspace } from './workspace.js';

function node(tag, text, cls = '') {
  const el = document.createElement(tag);
  el.textContent = text;
  el.className = cls;
  return el;
}
function action(text, run, cls = '') {
  const el = node('button', text, cls);
  el.type = 'button';
  el.onclick = run;
  return el;
}
// The picker and the inline review can be open at the same time.
function gitSurface(root) {
  const content = root.querySelector('.git-content');
  const message = root.querySelector('[role=status]');
  let sequence = 0, controller;

  function reset(title) {
    if (title) root.querySelector('h2').textContent = title;
    content.replaceChildren();
    content.scrollTop = 0;
    message.textContent = '';
  }
  async function request(options, render, quiet = false) {
    const path = getWorkspace();
    const id = ++sequence;
    controller?.abort();
    controller = new AbortController();
    if (!quiet) message.textContent = options.action === 'create' ? 'Creating worktree…' : 'Loading…';
    try {
      const res = await fetch('/api/workspace/git', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({path, ...options}), signal: controller.signal, cache: 'no-store',
      });
      const data = await res.json();
      if (id !== sequence || getWorkspace() !== path) return;
      if (!res.ok) throw new Error(data.detail || 'Cannot open this project.');
      message.textContent = '';
      render(data);
    } catch (error) {
      if (id === sequence) message.textContent = error.message;
    }
  }
  function cancel() {
    ++sequence;
    controller?.abort();
  }
  return {content, message, reset, request, cancel};
}

export function initChanges() {
  const activity = document.getElementById('topbar-activity-btn');
  const picker = document.getElementById('topbar-project-btn');
  if (!activity || !picker) return;
  const button = document.createElement('button');
  button.type = 'button';
  button.id = 'project-changes';
  button.className = 'activity';
  button.title = 'Review changes and conversation sources';
  button.setAttribute('aria-controls', 'git-panel');
  button.setAttribute('aria-expanded', 'false');
  button.setAttribute('aria-label', 'Changes');
  button.innerHTML = '<svg width="16" height="16" viewBox="0 0 20 20" stroke="currentColor" stroke-width="1.6" fill="none" aria-hidden="true"><path d="M5 6v8M5 12c0-4 10 0 10-6"/><circle cx="5" cy="4" r="2"/><circle cx="5" cy="16" r="2"/><circle cx="15" cy="4" r="2"/></svg><span>Changes</span>';
  activity.before(button);
  const drawer = document.createElement('dialog');
  drawer.className = 'workbench-drawer git-drawer';
  drawer.setAttribute('aria-labelledby', 'git-title');
  drawer.innerHTML = '<header><h2 id="git-title"></h2><button type="button" class="workbench-close" aria-label="Close">×</button></header><div class="git-content"></div><p role="status"></p>';
  document.body.append(drawer);
  const {content, message, reset, request, cancel} = gitSurface(drawer);
  let path, view, busy = false, saving = false;

  function close() {
    if (saving) return;
    cancel();
    drawer.close();
    content.replaceChildren();
  }
  function switchFolder() {
    if (busy) { message.textContent = 'Wait for the running task to finish.'; return; }
    close();
    openWorkspaceBrowser();
  }
  function activate(target, branch) {
    if (busy) { message.textContent = 'Wait for the running task to finish.'; return; }
    saving = false;
    close();
    setWorkspace(target, branch);
  }
  function openTree(target) {
    request({action: 'info', path: target}, data => activate(target, data.linked ? data.branch : ''));
  }
  function create(data) {
    view = 'create';
    reset('New worktree');
    const label = node('label', 'Branch name');
    const input = document.createElement('input');
    input.className = 'styled-prompt-input';
    input.value = 'codex/project-' + crypto.randomUUID().slice(0, 6);
    input.maxLength = 63;
    label.append(input);
    let ticket = crypto.randomUUID();
    input.oninput = () => { ticket = crypto.randomUUID(); };
    const form = document.createElement('form');
    const submit = node('button', 'Create and open', 'git-primary');
    submit.type = 'submit';
    form.append(label, node('p', 'Starts from the last commit on ' + data.branch + '. Your uncommitted changes stay in the original folder.'),
      node('p', 'The new folder will sit beside ' + getWorkspaceLabel() + '.'), submit);
    form.onsubmit = async event => {
      event.preventDefault();
      if (saving || busy) { message.textContent = 'Wait for the running task to finish.'; return; }
      const closeButton = drawer.querySelector('.workbench-close');
      saving = submit.disabled = input.disabled = closeButton.disabled = true;
      await request({action: 'create', ticket, branch: input.value.trim(), base: data.head}, result => activate(result.path, result.branch));
      saving = submit.disabled = input.disabled = closeButton.disabled = false;
    };
    content.append(action('‹ Back', project), form);
    input.focus();
    input.select();
  }
  function project() {
    if (saving) return;
    view = 'project';
    reset('Workspace');
    const settings = node('div', '', 'git-project');
    content.append(settings, action('Switch folder', switchFolder), action('Disconnect', () => {
      close(); clearWorkspace();
    }));
    request({action: 'summary'}, data => {
      const current = node('div', '', 'git-current');
      current.append(button.querySelector('svg').cloneNode(true), node('strong', getWorkspaceLabel(data.original) + ' · ' + data.branch), node('small', 'Current'));
      settings.append(current);
      if (data.linked) settings.append(action('Back to original', () => openTree(data.original)));
      for (const tree of data.trees) {
        const entry = action(tree.branch, () => openTree(tree.path));
        if (!tree.available) {
          entry.disabled = true;
          entry.textContent += ' · Folder unavailable';
        }
        settings.append(entry);
      }
      if (data.can_create && data.head !== '(initial)') {
        const add = action('+ New worktree', () => create(data), 'git-new');
        add.append(node('small', 'Work on a separate copy of this project.'));
        settings.append(add);
      } else if (data.docker) settings.append(node('p', 'New worktrees require the native desktop setup.'));
      else if (data.head === '(initial)') settings.append(node('p', 'Make a first commit before creating a worktree.'));
    });
  }
  picker.onclick = () => {
    path = getWorkspace();
    if (busy) {
      drawer.showModal();
      view = 'busy';
      reset('Workspace');
      message.textContent = 'Wait for the running task to finish before switching folders.';
      return;
    }
    if (!path || path === '/workspace') return openWorkspaceBrowser();
    drawer.showModal();
    project();
  };
  drawer.querySelector('.workbench-close').onclick = close;
  drawer.oncancel = event => {
    event.preventDefault();
    if (view === 'create') content.querySelector('button')?.click();
    else close();
  };

  const chat = document.getElementById('chat-container');
  const bar = document.getElementById('app-topbar');
  const panel = document.createElement('aside');
  panel.id = 'git-panel';
  panel.className = 'review-panel git-drawer';
  panel.hidden = true;
  panel.setAttribute('aria-label', 'Project changes');
  panel.innerHTML = '<div class="git-content"></div><p role="status"></p>';
  bar.after(panel);
  const changes = gitSurface(panel);
  let showingPatch = false, dismissed = false, selected, refreshTimer, hasSources = false;
  const refreshSources = initSources(panel, present => {
    hasSources = present;
    button.hidden = !selected && !present && panel.hidden;
    if (present && panel.hidden && !dismissed) visible(true);
  });
  new ResizeObserver(([entry]) => {
    chat.classList.toggle('git-wide', entry.borderBoxSize[0].inlineSize >= 800);
  }).observe(chat, {box: 'border-box'});

  function counts(data) {
    const totals = node('span', '', 'git-totals');
    totals.setAttribute('aria-label', data.plus + ' lines added, ' + data.minus + ' removed');
    totals.append(node('span', '+' + data.plus), node('span', '−' + data.minus));
    return totals;
  }
  function summary(expanded = false, page = 0, revision = '', quiet = false) {
    const {content, request, reset, cancel} = changes;
    showingPatch = false;
    if (!quiet) {
      reset();
      panel.scrollTop = 0;
      const heading = node('div', 'Changes', 'git-heading');
      heading.append(action('Refresh', () => summary(true), 'git-refresh'));
      content.append(heading);
    }
    request({page, revision}, data => {
      const previous = content.querySelector('[aria-expanded]');
      if (quiet && previous) {
        if (previous.dataset.revision === data.revision) return;
        expanded = previous.getAttribute('aria-expanded') === 'true';
      }
      const scroll = panel.scrollTop;
      content.replaceChildren(content.firstElementChild);
      const row = action('', () => {
        details.hidden = !details.hidden;
        row.setAttribute('aria-expanded', String(!details.hidden));
      }, 'git-row');
      row.append(button.querySelector('svg').cloneNode(true), node('strong', getWorkspaceLabel(data.original) + ' · ' + data.branch), counts(data));
      row.dataset.revision = data.revision;
      const details = node('div', '', 'git-files');
      details.hidden = !expanded;
      row.setAttribute('aria-expanded', String(expanded));
      content.append(row, details, node('p', data.count ? 'Uncommitted changes in this folder' : data.restricted ? 'Some changes are hidden.' : 'No changes', data.count ? 'git-caption git-hint' : 'git-caption'));
      if (data.restricted && data.count) content.append(node('p', 'Some files are hidden.'));
      data.files.forEach((file, i) => {
        const name = file.old ? file.old + ' → ' + file.name : file.name;
        const entry = node(file.preview ? 'button' : 'div', '', 'git-row');
        entry.append(node('span', name), node('small', file.kind + (file.staged ? ' · Staged' : '')));
        entry.title = name;
        if (file.preview) {
          entry.append(counts(file));
          entry.onclick = () => {
            showingPatch = true;
            const scroll = panel.scrollTop;
            const saved = [...content.childNodes];
            reset();
            const back = action('‹ Changes', () => {
              cancel();
              showingPatch = false;
              reset();
              content.append(...saved);
              entry.focus();
              panel.scrollTop = scroll;
            });
            content.append(back, node('strong', name));
            back.focus();
            request({file_id: page * 100 + i, revision: data.revision}, result => {
              const pre = node('pre', '');
              pre.tabIndex = 0;
              const patch = result.patch.replace(/^diff --git [\s\S]*?(?=^@@ )/m, '');
              for (const line of (patch || 'No net line changes.').split('\n')) {
                pre.append(node('span', line + '\n', line.startsWith('+') ? 'git-added' : line.startsWith('-') ? 'git-removed' : ''));
              }
              content.append(pre);
            });
          };
        }
        details.append(entry);
      });
      if (page) details.append(action('Previous files', () => summary(true, page - 1, data.revision)));
      if ((page + 1) * 100 < data.count) details.append(action('More files', () => summary(true, page + 1, data.revision)));
      panel.scrollTop = scroll;
    }, quiet);
  }
  function visible(show) {
    // Background tool events must not replace Activity while it is being read.
    if (show && activity.getAttribute('aria-expanded') === 'true') return;
    clearTimeout(refreshTimer);
    panel.hidden = !show;
    chat.classList.toggle('review-open', show);
    button.setAttribute('aria-expanded', String(show));
    changes.cancel();
    changes.reset();
    if (show && selected) summary(true);
    refreshSources();
  }
  button.onclick = () => {
    if (activity.getAttribute('aria-expanded') === 'true') activity.click();
    dismissed = !panel.hidden;
    visible(!dismissed);
  };
  function sync() {
    const current = getWorkspace();
    if (current === selected) return;
    selected = current;
    button.hidden = !current && !hasSources && panel.hidden;
    dismissed = false;
    if (!panel.hidden) visible(true);
    if (drawer.open && current !== path) {
      saving = false;
      close();
    }
  }
  function scheduleRefresh() {
    clearTimeout(refreshTimer);
    if (!selected || panel.hidden || showingPatch) return;
    refreshTimer = setTimeout(() => {
      if (!showingPatch && !panel.hidden) {
        summary(true, 0, '', true);
      }
    }, 450);
  }
  document.addEventListener('overflow-state-change', sync);
  window.addEventListener('zephyrus:workspace-tool', ({detail}) => {
    if (!selected || selected !== detail.workspace || dismissed) return;
    if (detail.done) scheduleRefresh();
    else if (panel.hidden) visible(true);
  });
  window.addEventListener('zephyrus:chat-busy-change', event => {
    busy = !!event.detail?.active;
    if (busy && event.detail.streaming && selected && panel.hidden && !dismissed) visible(true);
    if (!busy) scheduleRefresh();
  });
  sync();
}
