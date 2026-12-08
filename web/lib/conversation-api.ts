import { serviceUrl } from './service';
import type { SearchMethod } from './rag-types';
import type { ContextState, ConversationRecord, ConversationSummary } from './conversations';

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(serviceUrl(path), {
    ...options, headers: { 'Content-Type': 'application/json', ...options?.headers },
  });
  if (response.status === 204) return undefined as T;
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail ?? '对话操作失败');
  return data as T;
}

export const listConversations = (query = '') => request<ConversationSummary[]>(
  `/api/conversations?query=${encodeURIComponent(query)}`);
export const getConversation = (id: string) => request<ConversationRecord>(
  `/api/conversations/${encodeURIComponent(id)}`);
export const createConversation = (indexVersion: string) => request<ConversationRecord>(
  '/api/conversations', { method: 'POST', body: JSON.stringify({ index_version: indexVersion }) });
export const renameConversation = (id: string, title: string) => request<ConversationRecord>(
  `/api/conversations/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify({ title }) });
export const deleteConversation = (id: string) => request<void>(
  `/api/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' });
export const branchConversation = (id: string, turnIndex: number) => request<ConversationRecord>(
  `/api/conversations/${encodeURIComponent(id)}/branches`, {
    method: 'POST', body: JSON.stringify({ turn_index: turnIndex }),
  });
export const askConversation = (id: string, question: string, method: SearchMethod, indexVersion: string,
  signal?: AbortSignal) => request<{ conversation: ConversationRecord; context_state: ContextState }>(
  `/api/conversations/${encodeURIComponent(id)}/turns`, {
    method: 'POST', signal, body: JSON.stringify({ question, method, index_version: indexVersion }),
  });
