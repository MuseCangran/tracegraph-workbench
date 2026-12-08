export type SearchMethod = 'local' | 'global' | 'drift' | 'basic';
export type GraphEvidence = { evidence_text: string; source_path: string; source_locator: string; document_id: string; text_unit_id?: string; url?: string };
export type GraphNode = {
  id: string; human_readable_id: number; title: string; type: string; description: string;
  degree: number; frequency: number; text_unit_ids: string[]; evidence?: GraphEvidence[];
  original_title?: string; document_id?: string; scope?: string; aliases?: string[]; identity_context?: string;
};
export type GraphEdge = {
  id: string; human_readable_id: number; source: string; target: string; description: string;
  weight: number; text_unit_ids: string[]; evidence?: GraphEvidence[];
  predicate?: string; scope?: string; context?: string;
};
export type Community = { id: string; community: number; level: number; title?: string; parent: number; entity_ids: string[]; relationship_ids: string[] };
export type GraphPayload = {
  workspace: string; synthetic: boolean; source?: 'official' | 'enterprise'; label?: string; endpoint_kind?: 'id';
  revision?: string; nodes: GraphNode[]; edges: GraphEdge[]; communities?: Community[];
  metadata?: { strategy?: string; pipeline_version?: number; warnings?: string[] };
  stats: { entities: number; relationships: number; documents?: number; chunks?: number };
};
export type EvidenceSource = { id: string; label: string; excerpt: string; document_id: string; url: string };
export type ChatResponse = {
  answer: string; native_answer: string; method: SearchMethod; engine: string; context: Record<string, unknown>;
  sources: EvidenceSource[]; node_ids: string[]; edge_ids: string[]; index_version: string; synthetic: boolean;
  duration_ms?: number;
};
export type ChatMessage = { id: number; question: string; response?: ChatResponse; error?: string };
