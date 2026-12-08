import type { GraphPayload } from './rag-types';

// Legacy GraphRAG uses labels as endpoints. Resource graph IDs must never be
// collapsed by name: identical labels can refer to distinct source contexts.
export function normalizeGraph(graph: GraphPayload): GraphPayload {
  if (graph.endpoint_kind === 'id') return graph;
  const ids = new Set(graph.nodes.map((node) => node.id));
  const labels = new Map<string, string[]>();
  graph.nodes.forEach((node) => labels.set(node.title, [...(labels.get(node.title) ?? []), node.id]));
  const resolve = (value: string) => ids.has(value) ? value : labels.get(value)?.length === 1 ? labels.get(value)![0] : undefined;
  return {
    ...graph, endpoint_kind: 'id',
    edges: graph.edges.flatMap((edge) => {
      const source = resolve(edge.source), target = resolve(edge.target);
      return source && target ? [{ ...edge, source, target }] : [];
    }),
  };
}

export const emptyResourceGraph: GraphPayload = {
  workspace: 'official-graphrag', source: 'official', label: 'GraphRAG 官方索引',
  synthetic: false, endpoint_kind: 'id', nodes: [], edges: [],
  stats: { entities: 0, relationships: 0 },
};
