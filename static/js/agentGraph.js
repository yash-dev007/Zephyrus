// Pure task-graph layout + SVG renderer for the Agent Control Center.
// Nodes are the orchestrator plus every agent; edges are dependency edges.
// The layout is deterministic so the graph does not jump between polls.

const NODE_W = 184;
const NODE_H = 66;
const COL_GAP = 250;
const ROW_GAP = 92;
const PAD = 32;

export function buildGraph(agents) {
  const list = Array.isArray(agents) ? agents : [];
  const nodes = [{
    id: 'orchestrator',
    label: 'Orchestrator',
    role: 'orchestrator',
    status: 'running',
    task: 'Coordinating the team',
    depth: 0,
  }];
  const byId = new Map();
  for (const agent of list) {
    const id = String(agent.agent_id || '');
    if (!id) continue;
    const node = {
      id,
      label: String(agent.name || agent.role || id),
      role: String(agent.role || 'agent'),
      status: String(agent.status || 'pending'),
      task: String(agent.task || ''),
      depth: 1,
    };
    nodes.push(node);
    byId.set(id, node);
  }

  const edges = [];
  for (const agent of list) {
    const id = String(agent.agent_id || '');
    if (!id || !byId.has(id)) continue;
    const deps = Array.isArray(agent.depends_on) ? agent.depends_on : [];
    if (!deps.length) {
      edges.push({ from: 'orchestrator', to: id });
    } else {
      for (const dep of deps) {
        if (byId.has(String(dep))) edges.push({ from: String(dep), to: id });
      }
    }
  }

  // Longest-path depth with a bounded relaxation pass (cycles are rejected by
  // the backend, but a malformed snapshot must not hang the UI).
  for (let pass = 0; pass < 20; pass++) {
    let changed = false;
    for (const edge of edges) {
      const from = byId.get(edge.from) || nodes[0];
      const to = byId.get(edge.to);
      if (!to) continue;
      const next = (from.depth || 0) + 1;
      if (next > to.depth) {
        to.depth = next;
        changed = true;
      }
    }
    if (!changed) break;
  }

  const columns = new Map();
  for (const node of nodes) {
    const depth = node.depth || 0;
    if (!columns.has(depth)) columns.set(depth, []);
    columns.get(depth).push(node);
  }
  let maxRows = 0;
  for (const [depth, column] of columns) {
    column.sort((a, b) => a.label.localeCompare(b.label));
    maxRows = Math.max(maxRows, column.length);
    column.forEach((node, index) => {
      node.x = PAD + depth * COL_GAP;
      node.y = PAD + index * ROW_GAP;
    });
  }

  const width = PAD * 2 + (columns.size ? (columns.size - 1) * COL_GAP : 0) + NODE_W;
  const height = PAD * 2 + Math.max(1, maxRows) * ROW_GAP;
  return { nodes, edges, width, height, nodeWidth: NODE_W, nodeHeight: NODE_H };
}

function _nodeById(graph) {
  const map = new Map();
  for (const node of graph.nodes) map.set(node.id, node);
  return map;
}

function _edgePath(from, to) {
  const x1 = from.x + NODE_W;
  const y1 = from.y + NODE_H / 2;
  const x2 = to.x;
  const y2 = to.y + NODE_H / 2;
  const mid = (x1 + x2) / 2;
  return `M ${x1} ${y1} C ${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}`;
}

export function renderGraph(svg, graph, { selectedId, onSelect } = {}) {
  if (!svg) return;
  const ns = 'http://www.w3.org/2000/svg';
  const view = svg._agentGraphView || { x: 0, y: 0, scale: 1 };
  svg._agentGraphView = view;
  svg.setAttribute('viewBox', `0 0 ${graph.width} ${graph.height}`);
  svg.replaceChildren();

  const defs = document.createElementNS(ns, 'defs');
  const marker = document.createElementNS(ns, 'marker');
  marker.setAttribute('id', 'agent-graph-arrow');
  marker.setAttribute('viewBox', '0 0 10 10');
  marker.setAttribute('refX', '9');
  marker.setAttribute('refY', '5');
  marker.setAttribute('markerWidth', '6');
  marker.setAttribute('markerHeight', '6');
  marker.setAttribute('orient', 'auto-start-reverse');
  const arrow = document.createElementNS(ns, 'path');
  arrow.setAttribute('d', 'M 0 0 L 10 5 L 0 10 z');
  arrow.setAttribute('class', 'agent-graph-arrow');
  marker.appendChild(arrow);
  defs.appendChild(marker);
  svg.appendChild(defs);

  const root = document.createElementNS(ns, 'g');
  root.setAttribute('transform', `translate(${view.x} ${view.y}) scale(${view.scale})`);
  svg.appendChild(root);

  const byId = _nodeById(graph);
  for (const edge of graph.edges) {
    const from = byId.get(edge.from);
    const to = byId.get(edge.to);
    if (!from || !to) continue;
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', _edgePath(from, to));
    path.setAttribute('class', 'agent-graph-edge');
    path.setAttribute('marker-end', 'url(#agent-graph-arrow)');
    root.appendChild(path);
  }

  for (const node of graph.nodes) {
    const group = document.createElementNS(ns, 'g');
    group.setAttribute('class', `agent-graph-node status-${node.status}`);
    group.setAttribute('transform', `translate(${node.x} ${node.y})`);
    group.dataset.agentId = node.id;
    if (String(node.id) === String(selectedId)) group.classList.add('selected');
    group.setAttribute('tabindex', '0');
    group.setAttribute('role', 'button');
    group.setAttribute('aria-label', `${node.label} ${node.status}`);

    const rect = document.createElementNS(ns, 'rect');
    rect.setAttribute('width', String(NODE_W));
    rect.setAttribute('height', String(NODE_H));
    rect.setAttribute('rx', '8');
    rect.setAttribute('class', 'agent-graph-node-bg');
    group.appendChild(rect);

    const label = document.createElementNS(ns, 'text');
    label.setAttribute('x', '10');
    label.setAttribute('y', '20');
    label.setAttribute('class', 'agent-graph-label');
    label.textContent = node.label.slice(0, 26);
    group.appendChild(label);

    const status = document.createElementNS(ns, 'text');
    status.setAttribute('x', '10');
    status.setAttribute('y', '38');
    status.setAttribute('class', 'agent-graph-status');
    status.textContent = node.status;
    group.appendChild(status);

    const task = document.createElementNS(ns, 'text');
    task.setAttribute('x', '10');
    task.setAttribute('y', '54');
    task.setAttribute('class', 'agent-graph-task');
    task.textContent = node.task.slice(0, 30);
    group.appendChild(task);

    if (onSelect) {
      group.addEventListener('click', () => onSelect(node.id));
      group.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          onSelect(node.id);
        }
      });
    }
    root.appendChild(group);
  }

  // Pan + zoom. The view is kept on the SVG so a poll re-render preserves it.
  if (!svg._agentGraphBound) {
    svg._agentGraphBound = true;
    let dragging = false;
    let startX = 0;
    let startY = 0;
    svg.addEventListener('wheel', (event) => {
      event.preventDefault();
      const next = Math.min(2.5, Math.max(0.35, view.scale * (event.deltaY < 0 ? 1.1 : 0.9)));
      view.scale = next;
      root.setAttribute('transform', `translate(${view.x} ${view.y}) scale(${view.scale})`);
    }, { passive: false });
    svg.addEventListener('pointerdown', (event) => {
      dragging = true;
      startX = event.clientX - view.x;
      startY = event.clientY - view.y;
      svg.setPointerCapture?.(event.pointerId);
    });
    svg.addEventListener('pointermove', (event) => {
      if (!dragging) return;
      view.x = event.clientX - startX;
      view.y = event.clientY - startY;
      root.setAttribute('transform', `translate(${view.x} ${view.y}) scale(${view.scale})`);
    });
    svg.addEventListener('pointerup', () => { dragging = false; });
    svg.addEventListener('pointercancel', () => { dragging = false; });
  }
}
