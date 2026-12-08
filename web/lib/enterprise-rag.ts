import type { SourceLocator } from './media-locators';
import { knowledgeRequest } from './knowledge-api';
export type RetrievalConfig = {
  budget_policy?: 'usability-v1' | null;
  profile?: 'legacy' | 'fast' | 'standard' | 'deep';
  graph_strategy?: 'legacy' | 'og_domain' | 'proposition_ppr_beam' | 'relational_path' | 'ensemble';
  selection_strategy?: 'legacy' | 'og_reference' | 'og_budgeted' | 'task_path_coverage';
  adaptive_routing?: boolean; task_planning?: boolean; source_verification?: boolean; self_alignment?: boolean; seed_expansion?: boolean;
  graph_organization?: 'none' | 'kg2_mst';
  image_policy?: 'off' | 'auto' | 'fixed'; evaluation_selection?: 'atomic' | 'flat_top_k';
  projection_mode?: 'full_cached' | 'local_seeded'; projection_max_nodes?: number; projection_max_edges?: number;
  mode: 'dense' | 'bm25' | 'hybrid'; top_k: number; rrf_k: number; graph: boolean; rerank: boolean;
  cache: boolean; followup: boolean; rewrite: boolean; decompose: boolean; adjacent: boolean; parent_context: boolean; verify: boolean; context_tokens: number;
  max_model_calls: number; max_tool_calls: number; max_rounds: number; deadline_seconds: number;
};
export const defaultRetrieval: RetrievalConfig = { mode: 'hybrid', top_k: 20, rrf_k: 60, graph: false, rerank: false, followup: false, rewrite: false, decompose: false, adjacent: false, parent_context: true, verify: false, cache: false, context_tokens: 6000, max_model_calls: 6, max_tool_calls: 6, max_rounds: 2, deadline_seconds: 120 };
export type IndexState = { active_revision: string | null; items: { id: string; status: string; text_status: string; graph_status: string; error_code: string | null; job_id: string; documents: number; chunks: number; build_profile?: string; capabilities?: string[]; build_stages?: { stage: string; status: string; wall_ms?: number; process_peak_rss_kib?: number }[] }[] };
export type RAGConfiguration = { effective_budget?: {policy:string;profiles:Record<string,Partial<RetrievalConfig>>;question_characters:number;queue_wait_seconds:number|null}; limit_units?:Record<string,string>; query_defaults?: {retrieval:Partial<RetrievalConfig>;agent:Record<string,unknown>}; providers: Record<string, { status: string; provider: string | null; model: string | null; dimensions: number | null }> };
export type Evidence = { evidence_id: string; chunk_id: string | null; kb_id: string | null; document_name: string; document_version_id: string | null; content_revision_id: string | null; excerpt: string; display_text?: string; retrieved_by: string[]; origin: string; graph_paths: unknown[]; spans: { block_id: string; start: number; end: number; locator: { line_start?: number; line_end?: number; page?: number; bbox?: number[]; row_start?: number; row_end?: number; header_row?: number }; kind: string }[]; in_context: boolean; cited: boolean; original_url?: string; media_url?: string | null; source_kind?: 'text' | 'image' | 'table'; locator?: SourceLocator;
  observations?: {observation_id:string; method:string; uncertainty:string; text:string; region?:SourceLocator}[];
  table_result?: {operation:string; value:string|null; unit:string|null; cells:{address:string;value:string|number|null;unit:string|null;value_kind:string}[]} };
export type ContextBundle = { renderer?: string; estimation?: string; selection_trace?: unknown[]; evidence_ids: string[]; sent_text: string; sent_text_hash: string; estimated_tokens: number; token_budget: number; omitted: { evidence_id: string; reason: string }[] };
export type Run = { execution_state?:string; blocked_reason?:string|null; timing?:{submitted_at:string;started_at:string|null;finished_at:string|null;observed_at:string;queue_elapsed_seconds:number;execution_elapsed_seconds:number;queue_limit_seconds:number|null;execution_limit_seconds:number}; scope?: {user_id:string;revisions:Record<string,string>;permission_epochs:Record<string,number>;conversation_id?:string;attachment_ids?:string[]}; id: string; conversation_id: string; question: string; status: string; answer: string | null; citations: string[]; stop_reason: string | null; context_bundle: ContextBundle; verification: { status?: string }; usage: unknown; config: {retrieval: RetrievalConfig} };
export type Diagnostics = { execution_events?: {kind: string; payload: unknown; sequence: number}[]; raw_events: { channel: string; query: string; round: number; elapsed_ms: number; hits: { chunk_id: string; channel: string; rank: number; score: number | null }[] }[]; evidence: Evidence[]; context_bundle: ContextBundle; citations: string[] };
export const terminal = new Set(['answered', 'partial', 'refused', 'not_indexed', 'no_evidence', 'scope_invalid', 'tool_error', 'cancelled']);
export const runLabels: Record<string, string> = { queued: '等待执行', running: '检索与生成中', answered: '已回答', partial: '部分回答', refused: '证据不足', no_evidence: '未检索到证据', scope_invalid: '访问范围已失效', not_indexed: '未发布索引', tool_error: '工具或模型错误', cancelled: '已取消' };
export const ragRequest = knowledgeRequest;

export type KnowledgeView = { status: string; revision?: string; total: number; items: {id:string;text:string;mapping_status:string;source_ids:string[]}[]; facts: {id:string;subject:string;predicate:string;value:string;unit:string;business_version:string;conditions:Record<string,string>;exceptions:string[];polarity:string;proposition_id:string}[]; entities:{id:string;name:string;aliases:string[]}[] };

export type RunGraphNode = {id:string;kind:'entity'|'proposition'|'source';label:string;source_ids:string[];relation_to_run:string;kb_id:string;index_revision:string};
export type RunGraphEdge = {id:string;source:string;target:string;relation_label:string;association_only:boolean;description?:string;evidence_groups:string[][];evidence_status:string;origin:string;path_id:string;conditions:Record<string,string>;exceptions:string[];polarity:string;unit:string;business_version:string;applicability:string};
export type RunGraph = {schema_version:string;run_id:string;snapshot_id:string;scope_revision_fingerprint:string;status:'ready'|'no_graph'|'unavailable'|'building';view:'cited'|'related';nodes:RunGraphNode[];edges:RunGraphEdge[];sources:Pick<Evidence,'evidence_id'|'document_name'|'spans'|'locator'>[];paths:{id:string;node_ids:string[];edge_ids:string[];source_ids:string[];evidence_status:string}[];claim_links:unknown[];truncation:{has_more:boolean;next_cursor:string|null;reason:string|null};summary:{visible_nodes:number;visible_edges:number;visible_sources:number}};
