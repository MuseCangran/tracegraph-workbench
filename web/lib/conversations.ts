import type { ChatResponse, SearchMethod } from './rag-types';

export type ConversationTurn = {
  id: string; position: number; question: string; method: SearchMethod;
  response: ChatResponse; created_at: string;
};

export type ConversationSummary = {
  id: string; title: string; index_version: string; created_at: string; updated_at: string;
  parent_id: string | null; branch_turn: number | null; turn_count: number;
};

export type ConversationRecord = Omit<ConversationSummary, 'turn_count'> & {
  summary_text: string; summary_through: number; turns: ConversationTurn[];
};

export type ContextState = {
  included_turns: number; compressed_turns: number;
  summary_text: string; compression_error: boolean;
};

export function branchUrl(identifier: string, turnIndex: number) {
  if (!Number.isInteger(turnIndex) || turnIndex < 0) throw new Error('分支位置无效');
  return `/api/conversations/${encodeURIComponent(identifier)}/branches`;
}

export function canContinue(conversation: Pick<ConversationRecord, 'index_version'>, currentVersion?: string) {
  return Boolean(currentVersion && conversation.index_version === currentVersion);
}

export function exportConversation(conversation: Pick<ConversationRecord, 'title' | 'index_version' | 'turns'>) {
  const lines = [`# ${conversation.title}`, '', `索引版本：${conversation.index_version}`, ''];
  for (const turn of conversation.turns) {
    lines.push(`## 问题 ${turn.position + 1} · ${turn.method.toUpperCase()}`, '', turn.question, '',
      '### 回答', '', turn.response.answer, '');
    if (turn.response.sources?.length) {
      lines.push('来源：' + turn.response.sources.map(source => source.label).join('、'), '');
    }
  }
  return lines.join('\n');
}
