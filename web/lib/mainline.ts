import type { GraphPayload } from './rag-types';
export const methods = ['local', 'global', 'drift', 'basic'] as const;
export function filterCommunity(graph: GraphPayload, community: number | null): GraphPayload {
  if (community === null) return graph;
  const selected = graph.communities?.find(row => row.community === community);
  if (!selected) throw new Error('社区不存在，请刷新索引');
  const entities = new Set(selected.entity_ids), relationships = new Set(selected.relationship_ids);
  return { ...graph, nodes: graph.nodes.filter(node => entities.has(node.id)),
    edges: graph.edges.filter(edge => relationships.has(edge.id) && entities.has(edge.source) && entities.has(edge.target)) };
}
