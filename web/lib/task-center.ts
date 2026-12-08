export type TaskKind = 'query' | 'ingestion';
export type Task = {
  id: string; kind: TaskKind; title: string; status: string; stage: string;
  created_at: string; finished_at: string | null; cancel_requested: boolean;
  can_cancel: boolean; result: Record<string, unknown> | null; error: string | null;
  links: { conversation_id?: string; kb_id?: string };
};
export const taskKindLabels: Record<TaskKind, string> = { query: '问答', ingestion: '知识库构建' };
const statusLabels: Record<string, string> = {
  queued: '排队中', pending: '等待中', running: '执行中', succeeded: '已完成', failed: '失败',
  cancelled: '已取消', interrupted: '已中断', answered: '已回答', partial: '部分回答',
  refused: '已拒答', not_indexed: '尚未建立索引', no_evidence: '未找到证据', scope_invalid: '范围已失效', tool_error: '工具执行失败',
};
const activeStatuses = new Set(['queued', 'pending', 'running']);
export function taskStatusLabel(task: Task): string {
  if (task.cancel_requested && activeStatuses.has(task.status)) return '已请求停止 · 等待确认';
  return statusLabels[task.status] ?? task.status;
}
export function filterTasks(tasks: Task[], kind: TaskKind | 'all', status: string): Task[] {
  return tasks.filter(task => (task.kind === 'query' || task.kind === 'ingestion') && (kind === 'all' || task.kind === kind) && (
    status === 'all' || (status === 'active' ? activeStatuses.has(task.status) : task.status === status)
  ));
}
export function shouldClearTaskContent(status: number) { return [401, 403, 404, 410].includes(status); }

type ResultSummary = { answer?: string; facts: { label: string; value: string }[] };
export function summarizeTaskResult(task: Task): ResultSummary {
  const result = task.result ?? {};
  const summary: ResultSummary = { facts: [] };
  const fact = (label: string, value: unknown) => { if (typeof value === 'number' || typeof value === 'string') summary.facts.push({label, value: String(value)}); };
  if (task.kind === 'query') {
    if (typeof result.answer === 'string') summary.answer = result.answer;
    if (Array.isArray(result.citations)) fact('引用来源数', result.citations.length);
  } else if (task.kind === 'ingestion') {
    if (typeof result.kind === 'string') fact('处理内容', result.kind === 'ingest' ? '文档解析' : '知识库构建');
    fact('文档版本', result.document_version_id);
  }
  return summary;
}

/** Invalidates responses even when a transport has already completed or ignores abort. */
export class TaskRequestScope {
  private controller: AbortController | null = null;
  capture() {
    const controller = this.controller ??= new AbortController();
    return { signal: controller.signal, isCurrent: () => this.controller === controller && !controller.signal.aborted };
  }
  next() {
    this.cancel();
    const controller = new AbortController();
    this.controller = controller;
    return { signal: controller.signal, isCurrent: () => this.controller === controller && !controller.signal.aborted };
  }
  cancel() { this.controller?.abort(); this.controller = null; }
}

/** Retry stays in the existing workflow so its permissions and current scope are rechecked. */
export function taskRetryDestination(task:Pick<Task,'kind'|'status'|'links'>):{view:'chat'|'libraries';conversation?:string;library?:string}|null {
  if(task.kind==='ingestion'&&['failed','cancelled'].includes(task.status)&&task.links.kb_id)return {view:'libraries',library:task.links.kb_id};
  if(task.kind==='query'&&['tool_error','cancelled','partial','not_indexed','no_evidence','refused'].includes(task.status)&&task.links.conversation_id)return {view:'chat',conversation:task.links.conversation_id};
  return null;
}
