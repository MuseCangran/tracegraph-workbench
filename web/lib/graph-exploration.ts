import type { GraphEdge, GraphNode, GraphPayload } from './rag-types';

export type GraphIndex = ReturnType<typeof indexGraph>;
export function indexGraph(graph: GraphPayload) {
  const nodes = new Map(graph.nodes.map((n) => [n.id, n]));
  const adjacency = new Map(graph.nodes.map((n) => [n.id, [] as GraphEdge[]]));
  graph.edges.forEach((e) => {
    adjacency.get(e.source)?.push(e);
    if (e.source !== e.target) adjacency.get(e.target)?.push(e);
  });
  const visited = new Set<string>();
  const components: { id: string; nodes: GraphNode[]; edges: GraphEdge[]; representative: GraphNode }[] = [];
  const componentByNode = new Map<string, number>();
  for (const node of graph.nodes) {
    if (visited.has(node.id)) continue;
    const queue = [node.id], members: GraphNode[] = [], links = new Map<string, GraphEdge>();
    visited.add(node.id);
    for (let i = 0; i < queue.length; i++) {
      const id = queue[i]; members.push(nodes.get(id)!);
      for (const edge of adjacency.get(id) ?? []) {
        links.set(edge.id, edge);
        const other = edge.source === id ? edge.target : edge.source;
        if (nodes.has(other) && !visited.has(other)) { visited.add(other); queue.push(other); }
      }
    }
    members.sort((a, b) => (adjacency.get(b.id)?.length ?? 0) - (adjacency.get(a.id)?.length ?? 0) || a.title.localeCompare(b.title));
    components.push({ id: members[0].id, nodes: members, edges: [...links.values()], representative: members[0] });
  }
  components.sort((a, b) => b.edges.length - a.edges.length || b.nodes.length - a.nodes.length);
  components.forEach((c, i) => c.nodes.forEach((n) => componentByNode.set(n.id, i)));
  return { nodes, adjacency, components, componentByNode };
}

export function neighborhood(graph: GraphPayload, index: GraphIndex, anchor: string, depth: number, predicate = '', limit = 120) {
  const visited = new Set<string>();
  const queue: [string, number][] = [];
  if (index.nodes.has(anchor)) { queue.push([anchor, 0]); visited.add(anchor); }
  let truncated = false;
  for (let cursor = 0; cursor < queue.length; cursor++) {
    const [id, level] = queue[cursor];
    if (level >= depth) continue;
    for (const edge of index.adjacency.get(id) ?? []) {
      if (predicate && edge.predicate !== predicate && edge.description !== predicate) continue;
      const other = edge.source === id ? edge.target : edge.source;
      if (!index.nodes.has(other) || visited.has(other)) continue;
      if (visited.size >= limit) { truncated = true; continue; }
      visited.add(other); queue.push([other, level + 1]);
    }
  }
  const nodes = queue.map(([id]) => index.nodes.get(id)!);
  const edges = graph.edges.filter((e) => visited.has(e.source) && visited.has(e.target) && (!predicate || (e.predicate ?? e.description) === predicate));
  return { graph: { ...graph, nodes, edges, stats: { ...graph.stats, entities: nodes.length, relationships: edges.length } }, truncated };
}

export type Point = { x: number; y: number };
export function layoutNetwork(nodes: GraphNode[], edges: GraphEdge[], anchor: string): Map<string, Point> {
  // Bounded deterministic force layout with rectangular collision, no global all-pairs simulation.
  const positions = new Map<string, Point>();
  nodes.forEach((n, i) => {
    const angle = i * 2.399963, radius = 210 * Math.sqrt(i + 1);
    positions.set(n.id, n.id === anchor ? { x: 0, y: 0 } : { x: Math.cos(angle) * radius, y: Math.sin(angle) * radius });
  });
  for (let iteration = 0; iteration < 160; iteration++) {
    const forces = new Map(nodes.map((n) => [n.id, { x: 0, y: 0 }]));
    for (let i = 0; i < nodes.length; i++) for (let j = i + 1; j < nodes.length; j++) {
      const a = positions.get(nodes[i].id)!, b = positions.get(nodes[j].id)!;
      const dx = b.x - a.x || 0.01, dy = b.y - a.y || 0.01;
      const distance = Math.max(30, Math.hypot(dx, dy));
      const overlapX = 255 - Math.abs(dx), overlapY = 120 - Math.abs(dy);
      const force = Math.min(18, 2200 / (distance * distance));
      const fx = dx / distance * force, fy = dy / distance * force;
      forces.get(nodes[i].id)!.x -= fx; forces.get(nodes[i].id)!.y -= fy;
      forces.get(nodes[j].id)!.x += fx; forces.get(nodes[j].id)!.y += fy;
      if (overlapX > 0 && overlapY > 0) {
        const x = overlapX < overlapY ? Math.sign(dx) * overlapX * 0.3 : 0;
        const y = overlapY <= overlapX ? Math.sign(dy) * overlapY * 0.3 : 0;
        forces.get(nodes[i].id)!.x -= x; forces.get(nodes[i].id)!.y -= y;
        forces.get(nodes[j].id)!.x += x; forces.get(nodes[j].id)!.y += y;
      }
    }
    for (const e of edges) {
      if (e.source === e.target) continue;
      const a = positions.get(e.source), b = positions.get(e.target); if (!a || !b) continue;
      const dx = b.x - a.x, dy = b.y - a.y, distance = Math.max(1, Math.hypot(dx, dy));
      const force = (distance - 310) * 0.018;
      forces.get(e.source)!.x += dx / distance * force; forces.get(e.source)!.y += dy / distance * force;
      forces.get(e.target)!.x -= dx / distance * force; forces.get(e.target)!.y -= dy / distance * force;
    }
    nodes.forEach((node) => {
      if (node.id === anchor) return;
      const p = positions.get(node.id)!, f = forces.get(node.id)!;
      p.x += f.x - p.x * 0.001; p.y += f.y - p.y * 0.001;
    });
  }
  // Resolve residual card collisions after springs settle; keep the focus pinned.
  for (let pass = 0; pass < 100; pass++) {
    let collisions = 0;
    for (let i = 0; i < nodes.length; i++) for (let j = i + 1; j < nodes.length; j++) {
      const a = positions.get(nodes[i].id)!, b = positions.get(nodes[j].id)!;
      const dx = b.x - a.x, dy = b.y - a.y;
      const overlapX = 248 - Math.abs(dx), overlapY = 108 - Math.abs(dy);
      if (overlapX <= 0 || overlapY <= 0) continue;
      collisions++;
      const x = overlapX < overlapY ? (Math.sign(dx) || 1) * (overlapX + 0.1) : 0;
      const y = overlapY <= overlapX ? (Math.sign(dy) || 1) * (overlapY + 0.1) : 0;
      const aShare = nodes[i].id === anchor ? 0 : nodes[j].id === anchor ? 1 : 0.5;
      a.x -= x * aShare; a.y -= y * aShare;
      b.x += x * (1 - aShare); b.y += y * (1 - aShare);
    }
    if (!collisions) break;
  }
  return positions;
}

export function initialFocus(nodes: GraphNode[]) {
  return nodes.find((n) => n.degree >= 2 && n.degree <= 10 && /X-57|F-15/i.test(n.title))
    ?? nodes.find((n) => n.degree >= 2 && n.degree <= 10 && /vibration|振动|temperature|温度/i.test(n.title))
    ?? nodes.find((n) => n.degree >= 2 && n.degree <= 10) ?? nodes[0];
}
