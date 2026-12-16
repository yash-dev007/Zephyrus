import test from 'node:test';
import assert from 'node:assert/strict';

import { buildGraph } from '../../static/js/agentGraph.js';

function agent(id, status = 'running', depends_on = []) {
  return { agent_id: id, name: id, role: 'research', status, task: `task ${id}`, depends_on };
}

test('the orchestrator is the root and independent agents hang off it', () => {
  const graph = buildGraph([agent('a1'), agent('a2')]);
  assert.equal(graph.nodes[0].id, 'orchestrator');
  assert.deepEqual(
    graph.edges.map((edge) => `${edge.from}->${edge.to}`).sort(),
    ['orchestrator->a1', 'orchestrator->a2'],
  );
});

test('a dependency chain produces increasing depth', () => {
  const graph = buildGraph([
    agent('a1'),
    agent('a2', 'running', ['a1']),
    agent('a3', 'running', ['a2']),
  ]);
  const byId = Object.fromEntries(graph.nodes.map((node) => [node.id, node]));
  assert.equal(byId.a1.depth, 1);
  assert.equal(byId.a2.depth, 2);
  assert.equal(byId.a3.depth, 3);
  assert.deepEqual(
    graph.edges.map((edge) => `${edge.from}->${edge.to}`).sort(),
    ['a1->a2', 'a2->a3', 'orchestrator->a1'],
  );
});

test('parallel agents share a depth and do not overlap', () => {
  const graph = buildGraph([agent('a1'), agent('a2'), agent('a3')]);
  const byId = Object.fromEntries(graph.nodes.map((node) => [node.id, node]));
  assert.equal(byId.a1.depth, 1);
  assert.equal(byId.a2.depth, 1);
  assert.equal(byId.a3.depth, 1);
  const ys = [byId.a1.y, byId.a2.y, byId.a3.y];
  assert.equal(new Set(ys).size, 3);
});

test('a malformed cycle does not hang the layout', () => {
  const graph = buildGraph([
    agent('a1', 'running', ['a2']),
    agent('a2', 'running', ['a1']),
  ]);
  assert.ok(graph.nodes.length >= 3);
  assert.ok(graph.width > 0 && graph.height > 0);
});
