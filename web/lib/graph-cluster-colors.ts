import type { GraphPayload } from './rag-types';

// The overview positions entities around their type's category circle.
// Color that visible group as a whole, including its category hub.
export const CLUSTER_PALETTE = ['#2f6e91', '#438f78', '#7967a8', '#a17d4e', '#537fa2', '#647b4f', '#916346', '#a5656a'];
export const FALLBACK_CLUSTER_COLOR = '#788c9a';

export function graphClusterColors(graph: Pick<GraphPayload, 'nodes'>) {
  const counts = new Map<string, number>();
  const typesByNode = new Map<string, string>();
  for (const node of graph.nodes) {
    counts.set(node.type, (counts.get(node.type) ?? 0) + 1);
    typesByNode.set(node.id, node.type);
  }
  const types = [...counts.keys()].sort((a, b) => counts.get(b)! - counts.get(a)! || a.localeCompare(b));
  const colors = new Map(types.map((type, index) => [type, CLUSTER_PALETTE[index % CLUSTER_PALETTE.length]]));
  const typeColor = (type: string) => colors.get(type) ?? FALLBACK_CLUSTER_COLOR;
  return {
    typeColor,
    nodeColor: (id: string) => typeColor(typesByNode.get(id) ?? ''),
  };
}
