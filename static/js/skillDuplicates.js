function _skillTokens(sk) {
  return new Set(String([
    sk.name || '',
    sk.description || '',
    sk.when_to_use || '',
    ...(sk.tags || []),
  ].join(' ')).toLowerCase()
    .replace(/-\d+\b/g, '')
    .split(/[^a-z0-9]+/)
    .filter(t => t.length > 2 && !['the', 'and', 'with', 'for', 'from', 'using'].includes(t)));
}

function _baseSkillName(name) {
  return String(name || '').replace(/-\d+$/, '');
}

function _scoreDuplicateKeeper(sk) {
  return [
    (sk.status === 'published') ? 100000 : 0,
    (sk.uses || 0) * 100,
    Math.round((sk.confidence || 0) * 100),
    sk.audit_by_teacher ? -5 : 0,
    -String(sk.name || '').length / 1000,
  ].reduce((a, b) => a + b, 0);
}

export function findSkillDuplicates(list) {
  const parent = new Map();
  const byBase = new Map();
  const byToken = new Map();
  const tokenCounts = new Map();
  function find(name) {
    while (name !== parent.get(name)) {
      parent.set(name, parent.get(parent.get(name)));
      name = parent.get(name);
    }
    return name;
  }

  // Only skills with a common token can meet the Jaccard threshold.
  // Count shared tokens while indexing, including transitive matches.
  for (const skill of list) {
    const name = skill.name || skill.id;
    if (!name) continue;
    parent.set(name, name);
    const base = _baseSkillName(name);
    if (byBase.has(base)) parent.set(name, find(byBase.get(base)));
    else byBase.set(base, name);

    const tokens = _skillTokens(skill);
    tokenCounts.set(name, tokens.size);
    const overlaps = new Map();
    for (const token of tokens) {
      if (!byToken.has(token)) byToken.set(token, []);
      const previous = byToken.get(token);
      for (const other of previous) overlaps.set(other, (overlaps.get(other) || 0) + 1);
      previous.push(name);
    }
    for (const [other, shared] of overlaps) {
      if (shared / (tokens.size + tokenCounts.get(other) - shared) >= 0.38) {
        parent.set(find(other), find(name));
      }
    }
  }
  const groups = new Map();
  for (const sk of list) {
    const n = sk.name || sk.id;
    if (!n) continue;
    const root = find(n);
    if (!groups.has(root)) groups.set(root, []);
    groups.get(root).push(sk);
  }
  const meta = new Map();
  let idx = 1;
  for (const group of groups.values()) {
    if (group.length < 2) continue;
    const sorted = group.slice().sort((a, b) => _scoreDuplicateKeeper(b) - _scoreDuplicateKeeper(a));
    const keep = sorted[0].name || sorted[0].id;
    const groupNames = sorted.map(s => s.name || s.id).filter(Boolean);
    for (const sk of sorted) {
      const n = sk.name || sk.id;
      meta.set(n, { group: idx, keep: n === keep, keepName: keep, names: groupNames });
    }
    idx++;
  }
  return meta;
}
