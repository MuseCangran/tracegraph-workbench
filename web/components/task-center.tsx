'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Activity, ArrowUpRight, RefreshCw, Square } from 'lucide-react';
import { knowledgeRequest as api, KnowledgeApiError } from '@/lib/knowledge-api';
import type { ProductLocation } from '@/lib/product-navigation';
import { filterTasks, shouldClearTaskContent, summarizeTaskResult, taskRetryDestination, taskKindLabels, taskStatusLabel, TaskRequestScope, type Task, type TaskKind } from '@/lib/task-center';
import '@/app/tasks.css';

const taskKey = (task: Pick<Task, 'kind' | 'id'>) => `${task.kind}/${task.id}`;
const taskPath = (task: Pick<Task, 'kind' | 'id'>) => `/tasks/${task.kind}/${encodeURIComponent(task.id)}`;
const errorText = (error: unknown) => error instanceof Error ? error.message : '暂时无法连接服务，请重试。';
const requestSignal = (signal: AbortSignal) => AbortSignal.any([signal, AbortSignal.timeout(20000)]);
const stageLabels: Record<string, string> = { queued: '等待调度', completed: '处理完成', cancelled: '已取消', interrupted: '执行中断', failed: '处理失败', parsing: '解析文档', extracting: '抽取知识', indexing: '建立索引', publishing: '发布知识库', retrieving: '检索资料', generating: '生成回答' };
function formatTime(value: string | null) { if (!value) return '尚未结束'; const date = new Date(value); return Number.isNaN(date.valueOf()) ? value : date.toLocaleString('zh-CN', {hour12: false}); }

export function TaskCenter({ onNavigate }: { onNavigate: (location: ProductLocation) => void }) {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [kind, setKind] = useState<TaskKind | 'all'>('all');
  const [status, setStatus] = useState('all');
  const [selected, setSelected] = useState<Pick<Task, 'kind' | 'id'> | null>(null);
  const [detail, setDetail] = useState<Task | null>(null);
  const [listError, setListError] = useState('');
  const [detailError, setDetailError] = useState('');
  const [actionError, setActionError] = useState('');
  const [copyNotice, setCopyNotice] = useState('');
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [updated, setUpdated] = useState<string | null>(null);
  const [detailRevision, setDetailRevision] = useState(0);
  const [cancelling, setCancelling] = useState<string | null>(null);
  const listScope = useRef(new TaskRequestScope());
  const detailScope = useRef(new TaskRequestScope());
  const cancelScope = useRef(new TaskRequestScope());
  const listBusy = useRef(false);
  const cancellingRef = useRef<string | null>(null);
  const selectedRef = useRef(selected);
  selectedRef.current = selected;

  const refreshList = useCallback(async () => {
    const request = listScope.current.next();
    listBusy.current = true; setLoading(true);
    try {
      const result = await api<{ items: Task[] }>('/tasks?limit=100&include_ragas=false', { signal: requestSignal(request.signal) });
      if (request.isCurrent()) { setTasks(filterTasks(result.items, 'all', 'all')); setListError(''); setUpdated(new Date().toLocaleTimeString('zh-CN', {hour12: false})); }
    } catch (error) {
      if (request.isCurrent()) {
        setListError(errorText(error));
        if (error instanceof KnowledgeApiError && [401, 403].includes(error.status)) setTasks([]);
      }
    } finally { if (request.isCurrent()) { listBusy.current = false; setLoading(false); } }
  }, []);

  useEffect(() => {
    void refreshList();
    const timer = window.setInterval(() => { if (!listBusy.current) void refreshList(); }, 5000);
    return () => { window.clearInterval(timer); listScope.current.cancel(); cancelScope.current.cancel(); };
  }, [refreshList]);

  useEffect(() => {
    if (!selected) return;
    let busy = false;
    const refresh = async () => {
      if (busy || cancellingRef.current === taskKey(selected)) return;
      busy = true;
      const request = detailScope.current.next();
      setDetailLoading(true);
      try {
        const result = await api<Task>(taskPath(selected), { signal: requestSignal(request.signal) });
        if (taskKey(result) !== taskKey(selected)) throw new Error('任务详情与当前选择不一致，请刷新重试。');
        if (request.isCurrent()) { setDetail(result); setDetailError(''); }
      } catch (error) {
        if (request.isCurrent()) {
          setDetailError(errorText(error));
          if (error instanceof KnowledgeApiError && shouldClearTaskContent(error.status)) {
            setDetail(null);
            setTasks(rows => rows.filter(row => taskKey(row) !== taskKey(selected)));
          }
        }
      } finally { busy = false; if (request.isCurrent()) setDetailLoading(false); }
    };
    void refresh();
    const timer = window.setInterval(() => void refresh(), 5000);
    return () => { window.clearInterval(timer); detailScope.current.cancel(); };
  }, [selected, detailRevision]);

  function choose(task: Task) {
    detailScope.current.cancel();
    setDetail(null); setDetailError(''); setActionError(''); setCopyNotice('');
    const next = { kind: task.kind, id: task.id };
    selectedRef.current = next;
    setSelected(next);
  }
  function acceptTask(task: Task) {
    listScope.current.cancel(); listBusy.current = false; setLoading(false);
    setTasks(rows => [task, ...rows.filter(row => taskKey(row) !== taskKey(task))]);
  }
  async function cancelTask(task: Task) {
    if (cancellingRef.current || !task.can_cancel || task.cancel_requested) return;
    const key = taskKey(task);
    const request = cancelScope.current.next();
    cancellingRef.current = key; setCancelling(key); setActionError('');
    detailScope.current.cancel(); setDetailLoading(false);
    try {
      const result = await api<Task>(`${taskPath(task)}/cancel`, { method: 'POST', signal: requestSignal(request.signal) });
      if (!request.isCurrent()) return;
      if (taskKey(result) !== key) throw new Error('停止响应与当前任务不一致。');
      acceptTask(result);
      if (selectedRef.current && taskKey(selectedRef.current) === key) setDetail(result);
    } catch (error) {
      if (request.isCurrent() && selectedRef.current && taskKey(selectedRef.current) === key) setActionError(`停止请求未获确认：${errorText(error)} 请刷新任务状态后重试。`);
    } finally {
      if (request.isCurrent()) { cancellingRef.current = null; setCancelling(null); setDetailRevision(value => value + 1); }
    }
  }
  const retryDestination = detail ? taskRetryDestination(detail) : null;
  const visible = filterTasks(tasks, kind, status);
  return <section className="task-center" aria-labelledby="task-center-title">
    <header className="task-heading"><div><span className="task-eyebrow"><Activity size={16}/>工作空间任务</span><h1 id="task-center-title">任务中心</h1><p>查看问答与知识库构建的执行状态。</p></div><div className="task-heading-actions"><button onClick={() => onNavigate({view:'chat'})}>发起问答<ArrowUpRight size={15}/></button><button onClick={() => onNavigate({view:'libraries'})}>构建知识库<ArrowUpRight size={15}/></button></div></header>
    <div className="task-toolbar"><div className="task-filters"><label>任务类型<select value={kind} onChange={event => setKind(event.target.value as TaskKind | 'all')}><option value="all">全部类型</option>{Object.entries(taskKindLabels).map(([value,label]) => <option key={value} value={value}>{label}</option>)}</select></label><label>任务状态<select value={status} onChange={event => setStatus(event.target.value)}><option value="all">全部状态</option><option value="active">进行中</option><option value="succeeded">已完成</option><option value="answered">已回答</option><option value="partial">部分回答</option><option value="refused">已拒答</option><option value="no_evidence">未找到证据</option><option value="not_indexed">尚未建立索引</option><option value="scope_invalid">范围已失效</option><option value="tool_error">工具执行失败</option><option value="failed">失败</option><option value="cancelled">已取消</option><option value="interrupted">已中断</option></select></label></div><button className="task-refresh" onClick={() => { void refreshList(); setDetailRevision(value => value + 1); }}><RefreshCw size={15}/>{loading ? '刷新中…' : '刷新'}</button></div>
    <p className="task-refresh-note">每 5 秒自动刷新 · 最近 100 条{updated ? ` · 最近更新 ${updated}` : ''}</p>
    {listError && <p role="alert" className="task-error">任务列表刷新失败：{listError} {tasks.length > 0 && '当前显示上次成功获取的记录。'}</p>}
    <div className="task-columns"><section className="task-list" aria-label="任务列表" aria-busy={loading}>
      {!visible.length && <div className="task-empty"><Activity size={28}/><h2>{loading && !updated ? '正在读取任务…' : listError && !updated ? '暂时无法读取任务' : tasks.length ? '没有符合筛选条件的任务' : '暂无任务'}</h2><p>问答和知识库构建会自动显示在这里。</p></div>}
      {visible.map(task => <button key={taskKey(task)} className={`task-row${selected && taskKey(selected) === taskKey(task) ? ' is-selected' : ''}`} aria-pressed={!!selected && taskKey(selected) === taskKey(task)} onClick={() => choose(task)}><span className="task-row-top"><span>{taskKindLabels[task.kind]}</span><span className={`task-status task-status-${task.status}`}>{taskStatusLabel(task)}</span></span><strong>{task.title || '未命名任务'}</strong><span className="task-row-stage">{stageLabels[task.stage] ?? taskStatusLabel({...task, status:task.stage, cancel_requested:false})}</span><time dateTime={task.created_at}>{formatTime(task.created_at)}</time></button>)}
    </section><section className="task-detail" aria-label="任务详情" aria-busy={detailLoading}>
      {!selected && <div className="task-empty"><h2>选择任务查看详情</h2><p>查看当前阶段、执行结果与相关资料。</p></div>}
      {selected && <>{detailError && <p role="alert" className="task-error">详情刷新失败：{detailError}{detail && ' 当前显示上次获取的详情。'}</p>}{!detail && !detailError && <p role="status">正在读取详情…</p>}{detail && <><div className="task-detail-heading"><span>{taskKindLabels[detail.kind]}</span><span className={`task-status task-status-${detail.status}`}>{taskStatusLabel(detail)}</span></div><h2>{detail.title || '未命名任务'}</h2><dl className="task-metadata"><div><dt>当前阶段</dt><dd>{stageLabels[detail.stage] ?? (detail.stage ? taskStatusLabel({...detail, status:detail.stage, cancel_requested:false}) : '尚未开始')}</dd></div><div><dt>开始时间</dt><dd>{formatTime(detail.created_at)}</dd></div><div><dt>结束时间</dt><dd>{formatTime(detail.finished_at)}</dd></div><div><dt>任务 ID</dt><dd className="task-id"><code tabIndex={0}>{taskKey(detail)}</code><button aria-label="复制任务 ID" onClick={() => { void navigator.clipboard.writeText(taskKey(detail)).then(() => setCopyNotice('任务 ID 已复制，可用于命令行查看。')).catch(() => setCopyNotice('复制失败，请选中任务 ID 手动复制。')); }}>复制</button></dd></div></dl>
      {copyNotice && <p role="status" className="task-muted">{copyNotice}</p>}<div className="task-detail-actions">{retryDestination && <button onClick={() => onNavigate(retryDestination)}>{detail.kind === 'ingestion' ? '前往资料检查并重试' : '打开对话重新提问'}<ArrowUpRight size={15}/></button>}{detail.can_cancel && <button className="task-stop" disabled={!!cancelling || detail.cancel_requested} onClick={() => void cancelTask(detail)}><Square size={14}/>{cancelling === taskKey(detail) ? '正在请求停止…' : detail.cancel_requested ? '等待停止确认' : '停止任务'}</button>}{detail.links.conversation_id && <button onClick={() => onNavigate({view:'chat',conversation:detail.links.conversation_id})}>打开对话<ArrowUpRight size={15}/></button>}{detail.links.kb_id && <button onClick={() => onNavigate({view:'libraries',library:detail.links.kb_id})}>打开知识库<ArrowUpRight size={15}/></button>}</div>
      {retryDestination && <p className="task-muted">{detail.kind === 'ingestion' ? '进入知识库检查失败原因后，由有编辑权限的成员重试；不会在此重复提交。' : '打开原对话检查资料范围后，可重新提问。重新提问会创建新任务。'}</p>}
      {detail.cancel_requested && !detail.finished_at && <p className="task-notice" role="status">停止请求已提交，等待执行器确认。正在进行的外部调用可能仍会完成。</p>}
      {actionError && <p role="alert" className="task-error">{actionError}</p>}{detail.error && <section className="task-result"><h3>执行错误</h3><p className="task-error">{detail.error}</p></section>}{detail.result && <TaskResult task={detail}/>}{!detail.result && !detail.error && <p className="task-muted">暂无结果，完成后会在这里更新。</p>}</>}</>}
    </section></div>
  </section>;
}

function TaskResult({ task }: {task: Task}) {
  const summary = summarizeTaskResult(task);
  return <section className="task-result"><h3>执行结果</h3>
    {summary.answer && <p className="task-answer">{summary.answer}</p>}
    {!!summary.facts.length && <dl className="task-result-facts">{summary.facts.map(fact => <div key={fact.label}><dt>{fact.label}</dt><dd>{fact.value}</dd></div>)}</dl>}
    <details className="task-raw-result"><summary>查看原始记录</summary><pre tabIndex={0} aria-label="任务原始结果">{JSON.stringify(task.result, null, 2)}</pre></details>
  </section>;
}
