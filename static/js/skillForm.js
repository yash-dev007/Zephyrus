import ui from './ui.js';

export function startSkill() {
  document.querySelector('[data-memory-tab="add"]').click();
  document.getElementById('skill-entry').open = true;
  document.getElementById('new-skill-title').focus();
}

function showProgress(status, percent, stage) {
  let bar = status.querySelector('progress');
  if (!bar) {
    bar = document.createElement('progress');
    bar.max = 100;
    bar.setAttribute('aria-label', 'Skill import');
    status.replaceChildren(document.createElement('span'), bar);
  }
  status.firstChild.textContent = stage + ' ' + percent + '%';
  bar.value = percent;
  if (percent === 0) status.scrollIntoView({ block: 'nearest' });
}

async function readImport(response, status) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw new Error('Connection closed before import completed.');
      pending += value;
      const lines = pending.split('\n');
      pending = lines.pop();
      for (const line of lines) {
        if (!line.startsWith('data:')) continue;
        const event = JSON.parse(line.slice(5));
        if (event.error) throw new Error(event.error);
        showProgress(status, event.percent, event.stage);
        if (event.ok) return event;
      }
    }
  } finally {
    reader.cancel().catch(() => {});
  }
}

async function save(path, payload, button, afterSave) {
  if (button.disabled) return;
  button.disabled = true;
  const status = path === 'import-from-url' && document.getElementById('skill-import-status');
  try {
    if (status) showProgress(status, 0, 'Checking link');
    const response = await fetch('/api/skills/' + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: status ? 'text/event-stream' : 'application/json' },
      body: JSON.stringify(payload),
    });
    const streaming = status && response.ok && response.headers.get('content-type')?.includes('text/event-stream');
    const data = streaming ? await readImport(response, status) : await response.json();
    if (!response.ok) throw new Error(data.detail || data.error || 'Check your entries and retry.');
    if (status) {
      if (!streaming) showProgress(status, 100, 'Imported');
      // Let the completion state paint before switching to the Skills tab.
      await new Promise(resolve => setTimeout(resolve, 350));
      status.textContent = '';
    }
    await afterSave(data.skill.name);
    ui.showToast(data.deduped ? 'Opened the existing skill.' :
      path === 'add' ? 'Draft saved. Review it, then publish to use in chat.' : 'Skill imported.');
    return true;
  } catch (error) {
    if (status) status.textContent = 'Import failed. ' + error.message;
    else ui.showError('Could not save skill. ' + error.message);
    return false;
  } finally {
    button.disabled = false;
  }
}

export function bindSkillForm(afterSave) {
  const byId = id => document.getElementById(id);
  byId('skills-new')?.addEventListener('click', startSkill);
  const form = byId('skill-create');
  form?.addEventListener('submit', async event => {
    event.preventDefault();
    for (const field of form.querySelectorAll('[required]')) {
      if (!field.value.trim()) {
        field.focus();
        ui.showError('Enter ' + field.closest('label').textContent.trim().toLowerCase() + '.');
        return;
      }
    }
    const value = key => byId('new-skill-' + key).value.trim();
    const payload = {
      name: value('title'),
      description: value('problem'),
      when_to_use: value('problem'),
      procedure: value('solution').split('\n').map(line =>
        line.replace(/^\s*(?:[-*]|\d+[.)])\s+/, '').trim()).filter(Boolean),
      tags: value('tags').split(',').map(tag => tag.trim()).filter(Boolean),
      category: 'general',
      status: 'draft',
    };
    if (await save('add', payload, byId('add-skill-btn'), afterSave)) form.reset();
  });

  const url = byId('skill-import-url');
  const button = byId('skill-import-url-btn');
  button?.addEventListener('click', async () => {
    if (!url.value.trim()) return ui.showError('Paste a GitHub or skills.sh URL first.');
    if (await save('import-from-url', { url: url.value.trim() }, button, afterSave)) url.value = '';
  });
  url?.addEventListener('keydown', event => {
    if (event.key === 'Enter') button.click();
  });
}
