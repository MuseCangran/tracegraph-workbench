import { serviceUrl } from './service';

export type Account = { id: string; email: string; preview?: boolean };
export type KnowledgeBase = { id: string; name: string; role: 'admin' | 'editor' | 'reader' };
export type DocumentVersion = { id: string; number: number; status: string; byte_size: number; sha256: string; parser_version: string | null; created_at: string };
export type IngestionJob = { id: string; status: string; stage: string; attempt_count: number; cancel_requested: boolean; error_message: string | null; pending_delivery?: boolean; attempts?: { number: number; status: string; error_code: string | null; started_at: string; finished_at: string | null }[] };
export type ManagedDocument = { id: string; name: string; version: DocumentVersion; job: IngestionJob; query_ready: boolean };
export type BlockPreview = { document_name: string; version: DocumentVersion; chunk_count: number; total: number; items: { id: string; kind: string; text: string; locator: { line_start?: number; line_end?: number; page?: number; row_start?: number; row_end?: number; bbox?: number[] }; quality_status: string }[] };
export type Member = { user_id: string; email: string; role: KnowledgeBase['role'] };
export class KnowledgeApiError extends Error {
  constructor(message: string, public status: number) { super(message); }
}
export async function knowledgeRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set('X-Requested-With', 'GraphRAG');
  if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type', 'application/json');
  const response = await fetch(serviceUrl(`/api${path}`), { ...options, headers, credentials: 'include', signal: options.signal ?? AbortSignal.timeout(20000) });
  if (response.status === 204) return undefined as T;
  let data;
  try { data = await response.json(); } catch { throw new KnowledgeApiError('服务返回了无效内容，请检查 API 是否启动', response.status); }
  if (!response.ok) {
    if (response.status === 401 && typeof window !== 'undefined') window.dispatchEvent(new Event('workbench:session-expired'));
    const detail = typeof data.detail === 'string' ? data.detail : '请求格式无效，请检查填写内容';
    throw new KnowledgeApiError(detail, response.status);
  }
  return data as T;
}
export const documentStatus: Record<string, string> = { queued: '等待解析', parsing: '解析中', parsed: '已解析 · 待建索引', partial: '部分解析 · 检查缺失内容', failed: '解析失败', cancelled: '已取消', deleted: '已删除' };
export const jobStatus: Record<string, string> = { queued: '排队中', running: '执行中', succeeded: '解析完成', failed: '失败', cancelled: '已取消' };
