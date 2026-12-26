// The workbench is a view of the current transcript, never a second run store.
export function initWorkbench({ getWorkspace, getWorkspaceLabel, openWorkspaceBrowser }) {
  const root = document.getElementById('chat-container');
  const history = document.getElementById('chat-history');
  if (!root || !history || document.getElementById('workbench-bar')) return;
  const bar = document.createElement('div');
  bar.id = 'workbench-bar';
  bar.className = 'workbench-bar';
  bar.innerHTML = `<button type="button" class="workbench-workspace" aria-label="Select workspace"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/></svg><span>Select workspace</span><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg></button><span class="workbench-state" role="status">Ready</span><button type="button" class="workbench-activity" aria-controls="activity-panel" aria-expanded="false">Activity <span>0</span></button>`;
  root.querySelector('.chat-top-bar').after(bar);
  const workspaceButton = bar.querySelector('.workbench-workspace');
  workspaceButton.addEventListener('click', () => {
    // Workspaces only apply in Agent mode — switch mode instead of dead-ending.
    if (document.getElementById('mode-chat-btn')?.classList.contains('active')) {
      document.getElementById('mode-agent-btn')?.click();
    }
    openWorkspaceBrowser();
  });
  const state = bar.querySelector('.workbench-state');
  const activityButton = bar.querySelector('.workbench-activity');
  const topbarActivity = document.getElementById('topbar-activity-btn');
  const panel = document.createElement('aside');
  panel.id = 'activity-panel';
  panel.className = 'review-panel';
  panel.hidden = true;
  panel.setAttribute('aria-labelledby', 'workbench-activity-title');
  panel.innerHTML = `<header class="git-heading"><h2 id="workbench-activity-title">Activity</h2><button type="button" class="workbench-close" aria-label="Close activity"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button></header><div class="workbench-filters"><input type="search" aria-label="Search tool activity" placeholder="Find a command or tool…"><label><input type="checkbox"> Errors only</label></div><p class="workbench-summary" role="status"></p><div class="workbench-activity-list"></div>`;
  bar.before(panel);
  const search = panel.querySelector('input[type=search]');
  const errorsOnly = panel.querySelector('input[type=checkbox]');
  const list = panel.querySelector('.workbench-activity-list');
  const summary = panel.querySelector('.workbench-summary');
  let busy = !!window.__zephyrusChatBusy;
  let scheduled = false;
  let lastSignature = '';
  let lastNodes = [];
  const nodes = () => [...history.querySelectorAll('.agent-thread-node')].flatMap(node => {
    const agents = node.querySelectorAll('.agent-receipt');
    return agents.length ? [...agents] : [node];
  });
  const describe = node => ({
    name: node.querySelector('.agent-thread-tool')?.textContent.trim() || 'Tool',
    command: node.querySelector('.agent-thread-preview')?.textContent.trim()
      || node.querySelector('.agent-thread-cmd')?.textContent.trim() || '',
    status: node.classList.contains('running') ? 'Running'
      : node.classList.contains('error') ? 'Error'
      : node.querySelector('.agent-thread-status')?.textContent.trim() || 'Finished',
  });
  function renderActivity() {
    const all = nodes();
    const query = search.value.trim().toLowerCase();
    const visible = all.map(node => ({ node, ...describe(node) })).filter(item =>
      (!errorsOnly.checked || ['Error', 'Failed', 'Interrupted', 'Timed out', 'Conflict'].includes(item.status))
      && `${item.name} ${item.command}`.toLowerCase().includes(query));
    summary.textContent = all.length ? `${visible.length} of ${all.length} activities` : '';
    // Avoid replacing focused rows for unrelated transcript/token updates.
    const signature = JSON.stringify(visible.map(({ name, command, status }) => [name, command, status]));
    if (visible.length && signature === lastSignature && list.childElementCount
        && visible.length === lastNodes.length && visible.every((item, i) => item.node === lastNodes[i])) return;
    lastSignature = signature;
    lastNodes = visible.map(item => item.node);
    list.replaceChildren();
    if (!visible.length) {
      const empty = document.createElement('p');
      empty.className = 'workbench-empty';
      empty.textContent = all.length ? 'No matching activity. Try another search or turn off the error filter.'
        : 'Tool activity appears here when the agent reads files, runs commands, or makes changes.';
      list.append(empty);
    }
    visible.forEach(({ node, name, command, status }) => {
      const row = document.createElement('button');
      row.type = 'button';
      row.className = 'workbench-activity-row';
      row.dataset.status = status.toLowerCase();
      row.setAttribute('aria-label', `${name}: ${status}. Show in conversation`);
      const heading = document.createElement('span');
      heading.className = 'workbench-row-heading';
      heading.textContent = name;
      const badge = document.createElement('span');
      badge.className = 'workbench-row-status';
      badge.textContent = status;
      const preview = document.createElement('code');
      preview.textContent = command || 'Show tool output';
      row.append(heading, badge, preview);
      row.addEventListener('click', () => {
        if (!root.classList.contains('git-wide')) setActivity(false);
        if (node.matches('.agent-receipt')) {
          node.focus({ preventScroll: true });
          node.scrollIntoView({ block: 'center', behavior: 'instant' });
          return;
        }
        if (node.classList.contains('step-folded')) {
          let summary = node.previousElementSibling;
          while (summary && !summary.classList.contains('step-summary')) summary = summary.previousElementSibling;
          summary?.click();
        }
        node.classList.add('open');
        const target = node.querySelector('.agent-thread-header') || node;
        target.setAttribute('tabindex', '0');
        target.setAttribute('aria-expanded', 'true');
        target.focus({ preventScroll: true });
        node.scrollIntoView({ block: 'center', behavior: 'instant' });
      });
      list.append(row);
    });
  }
  function update() {
    scheduled = false;
    const path = getWorkspace();
    const chatMode = document.getElementById('mode-chat-btn')?.classList.contains('active');
    const researchMode = !!document.getElementById('research-toggle')?.checked;
    const intro = document.querySelector('.workbench-intro');
    // Restore the centered logo-led welcome whenever a workspace is set OR
    // when the user is in Chat / Research mode (onboarding only applies to
    // Agent mode before a workspace is picked).
    const showLogoHero = !!path || !!chatMode || researchMode;
    root.classList.toggle('workspace-ready', showLogoHero);
    if (intro) intro.hidden = showLogoHero;
    // '/workspace' (Docker alias) resolves via getWorkspaceLabel to the real
    // project name or the 'Select workspace' call-to-action — never the
    // bare word 'workspace'.
    workspaceButton.querySelector('span').textContent = getWorkspaceLabel
      ? getWorkspaceLabel(path)
      : (path ? path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || path : 'Select workspace');
    workspaceButton.title = path || 'Select workspace';
    workspaceButton.disabled = false;
    const folderButton = document.getElementById('workbench-choose-folder');
    if (folderButton) folderButton.textContent = path ? 'Change project folder' : 'Choose project folder';
    const folderHint = document.querySelector('.workbench-start > span');
    if (folderHint) folderHint.textContent = path ? 'Project selected. Describe your task below.' : 'Give the agent a place to work';
    if (chatMode) workspaceButton.title = 'Choose a workspace (switches to Agent mode)';
    const all = nodes();
    const running = all.filter(node => node.dataset.state === 'running' || node.classList.contains('running')).length;
    const errors = all.filter(node => ['failed', 'timed-out'].includes(node.dataset.state) || node.classList.contains('error')).length;
    const status = busy ? (running ? `Running ${running} tool${running === 1 ? '' : 's'}` : 'Working…') : 'Ready';
    if (state.textContent !== status) state.textContent = status;
    state.dataset.busy = String(busy);
    activityButton.querySelector('span').textContent = String(all.length);
    activityButton.setAttribute('aria-label', `Session activity: ${all.length} tool calls, ${errors} errors`);
    activityButton.dataset.errors = String(errors > 0);
    if (!panel.hidden) renderActivity();
  }
  function schedule() {
    if (!scheduled) { scheduled = true; requestAnimationFrame(update); }
  }
  new MutationObserver(schedule).observe(history, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
  window.addEventListener('zephyrus:chat-busy-change', event => { busy = !!event.detail?.active; schedule(); });
  document.addEventListener('overflow-state-change', schedule);
  function setActivity(show) {
    if (show) {
      root.querySelector('#project-changes[aria-expanded=true]')?.click();
      renderActivity();
    }
    panel.hidden = !show;
    root.classList.toggle('review-open', show);
    activityButton.setAttribute('aria-expanded', String(show));
    topbarActivity?.setAttribute('aria-expanded', String(show));
    if (show) search.focus();
  }
  let activityOpener;
  function closeActivity() {
    setActivity(false);
    activityOpener.focus();
  }
  function toggleActivity(event) {
    activityOpener = event.currentTarget;
    setActivity(panel.hidden);
  }
  activityButton.addEventListener('click', toggleActivity);
  topbarActivity?.addEventListener('click', toggleActivity);
  panel.querySelector('.workbench-close').addEventListener('click', closeActivity);
  panel.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      closeActivity();
    }
  });
  search.addEventListener('input', renderActivity);
  errorsOnly.addEventListener('change', renderActivity);
  document.querySelectorAll('[data-workbench-prompt]').forEach(button => button.addEventListener('click', () => {
    const input = document.getElementById('message');
    if (!input) return;
    input.value = input.value.trim() ? `${input.value}\n\n${button.dataset.workbenchPrompt}` : button.dataset.workbenchPrompt;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
  }));
  document.getElementById('workbench-choose-folder')?.addEventListener('click', openWorkspaceBrowser);
  update();
}
