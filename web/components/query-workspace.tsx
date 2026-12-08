'use client';

import { useEffect, useRef, useState } from 'react';
import { ArrowUp, BookOpen, CircleAlert, Copy, Download, FileText, GitBranch, Menu, MessageSquare, Network, Pencil, Plus, RotateCcw, Search, StopCircle, Trash2, X } from 'lucide-react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Button } from '@/components/ui/button';
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select';
import { Textarea } from '@/components/ui/textarea';
import { Spinner } from '@/components/ui/spinner';
import { methods } from '@/lib/mainline';
import { serviceUrl } from '@/lib/service';
import { askConversation, branchConversation, createConversation, deleteConversation, getConversation, listConversations, renameConversation } from '@/lib/conversation-api';
import { canContinue, exportConversation } from '@/lib/conversations';
import type { ConversationRecord, ConversationSummary, ContextState } from '@/lib/conversations';
import type { ChatResponse, GraphPayload, SearchMethod } from '@/lib/rag-types';

const labels: Record<SearchMethod, string> = { local: 'Local · 局部问答', global: 'Global · 全局综述', drift: 'DRIFT · 深入探索', basic: 'Basic · 文本检索' };
const hints: Record<SearchMethod, string> = {
  local: '结合实体、关系、原文与社区报告查找具体问题。', global: '基于层次社区报告形成全局综述。',
  drift: '由社区线索展开局部搜索，可能需要更多模型调用。', basic: '通过原文向量检索回答问题。',
};
const message = (error: unknown) => error instanceof Error ? error.message : '操作失败，请重试。';

export function QueryWorkspace({ graph, onExplore }: { graph: GraphPayload; onExplore: (id: string) => void }) {
  const [sessions, setSessions] = useState<ConversationSummary[]>([]);
  const [active, setActive] = useState<ConversationRecord | null>(null);
  const [selected, setSelected] = useState<ChatResponse | null>(null);
  const [search, setSearch] = useState('');
  const [method, setMethod] = useState<SearchMethod>('local');
  const [question, setQuestion] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [pending, setPending] = useState('');
  const [contextState, setContextState] = useState<ContextState | null>(null);
  const [editing, setEditing] = useState<number | null>(null);
  const [editText, setEditText] = useState('');
  const [renaming, setRenaming] = useState(false);
  const [titleDraft, setTitleDraft] = useState('');
  const [historyOpen, setHistoryOpen] = useState(false);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const request = useRef<AbortController | null>(null);
  const end = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    let live = true;
    void listConversations().then(async items => {
      if (!live) return;
      setSessions(items);
      const first = items.find(item => item.index_version === graph.revision) ?? items[0];
      if (first) {
        const loaded = await getConversation(first.id);
        if (live) { setActive(loaded); setSelected(loaded.turns.at(-1)?.response ?? null); setMethod(loaded.turns.at(-1)?.method ?? 'local'); }
      }
    }).catch(issue => { if (live) setError(message(issue)); });
    return () => { live = false; request.current?.abort(); };
  }, [graph.revision]);
  useEffect(() => { end.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }); }, [active?.turns.length, pending]);
  async function refreshList(filter = search) { setSessions(await listConversations(filter)); }
  async function openConversation(id: string) {
    if (busy) return;
    try {
      const chat = await getConversation(id);
      setActive(chat); setSelected(chat.turns.at(-1)?.response ?? null); setMethod(chat.turns.at(-1)?.method ?? 'local');
      setContextState(null); setError(''); setHistoryOpen(false); setEditing(null);
    } catch (issue) { setError(message(issue)); }
  }
  async function newConversation() {
    if (busy || !graph.revision) return;
    try {
      const chat = await createConversation(graph.revision);
      setActive(chat); setSelected(null); setQuestion(''); setContextState(null); setError(''); setHistoryOpen(false);
      await refreshList();
    } catch (issue) { setError(message(issue)); }
  }
  async function runQuestion(text: string, chosen: SearchMethod, target?: ConversationRecord) {
    if (busy || !text.trim() || !graph.revision) return;
    const clean = text.trim(); const controller = new AbortController(); request.current = controller;
    setBusy(true); setPending(clean); setError(''); setQuestion('');
    try {
      const chat = target ?? active ?? await createConversation(graph.revision);
      if (!canContinue(chat, graph.revision)) throw new Error('此对话属于旧索引，请先新建对话。');
      setActive(chat);
      const result = await askConversation(chat.id, clean, chosen, graph.revision, controller.signal);
      setActive(result.conversation); setContextState(result.context_state);
      setSelected(result.conversation.turns.at(-1)?.response ?? null);
      try { await refreshList(); }
      catch { setError('回答已保存，但历史列表刷新失败。'); }
    } catch (issue) {
      setError(controller.signal.aborted ? '已取消等待。后台查询可能仍在运行，请稍后重新打开会话。' : message(issue));
      setQuestion(clean);
    } finally { if (request.current === controller) request.current = null; setPending(''); setBusy(false); }
  }
  async function branchAndAsk(index: number, text: string, chosen: SearchMethod) {
    if (!active || busy || !canContinue(active, graph.revision)) return;
    try {
      const branch = await branchConversation(active.id, index);
      setActive(branch); setSelected(branch.turns.at(-1)?.response ?? null); setEditing(null);
      await refreshList(); await runQuestion(text, chosen, branch);
    } catch (issue) { setError(message(issue)); }
  }
  async function saveTitle() {
    if (!active) return;
    try { setActive(await renameConversation(active.id, titleDraft.trim())); setRenaming(false); await refreshList(); }
    catch (issue) { setError(message(issue)); }
  }
  async function removeConversation() {
    if (!active || busy || !window.confirm(`删除“${active.title}”及其中的问答？`)) return;
    try {
      await deleteConversation(active.id); const items = await listConversations(search); setSessions(items);
      const next = items[0] ? await getConversation(items[0].id) : null;
      setActive(next); setSelected(next?.turns.at(-1)?.response ?? null); setError('');
    } catch (issue) { setError(message(issue)); }
  }
  function downloadConversation() {
    if (!active) return;
    const url = URL.createObjectURL(new Blob([exportConversation(active)], { type: 'text/markdown;charset=utf-8' }));
    const link = document.createElement('a'); link.href = url;
    link.download = `${active.title.replace(/[\\/:*?"<>|]/g, '_')}.md`; link.click(); URL.revokeObjectURL(url);
  }
  const stale = Boolean(active && !canContinue(active, graph.revision));
  const related = active?.parent_id ? sessions.filter(item => item.id === active.parent_id || item.parent_id === active.parent_id)
    : sessions.filter(item => item.parent_id === active?.id);

  return <div className="wb-query-layout">
    <aside className={`wb-history ${historyOpen ? 'is-open' : ''}`} aria-label="对话历史">
      <div className="wb-history-head"><strong>对话历史</strong><Button variant="ghost" size="sm" className="wb-drawer-only" onClick={() => setHistoryOpen(false)} aria-label="关闭历史"><X /></Button></div>
      <Button className="wb-new-chat" onClick={() => void newConversation()} disabled={busy}><Plus />新建对话</Button>
      <label className="wb-history-search"><Search /><input aria-label="搜索对话" placeholder="搜索标题和问题" value={search} onChange={event => { const value = event.target.value; setSearch(value); void refreshList(value).catch(issue => setError(message(issue))); }} /></label>
      <div className="wb-session-list">{sessions.map(item => <button key={item.id} className={`wb-session ${active?.id === item.id ? 'is-active' : ''}`} onClick={() => void openConversation(item.id)} disabled={busy}>
        <MessageSquare /><span><strong>{item.title}</strong><small>{item.turn_count} 轮 · {item.index_version.slice(0, 8)}{item.parent_id ? ' · 分支' : ''}</small></span>
      </button>)}{!sessions.length && <p className="wb-session-empty">{search ? '没有匹配的对话' : '还没有对话记录'}</p>}</div>
      <p className="wb-history-foot">记录保存在本地工作台服务</p>
    </aside>

    <section className="wb-chat" aria-label="GraphRAG 智能问答">
      <header className="wb-chat-head">
        <Button variant="ghost" size="sm" className="wb-drawer-only" onClick={() => setHistoryOpen(true)} aria-label="打开历史"><Menu /></Button>
        <div className="wb-chat-title">{renaming && active ? <div className="wb-title-edit"><input aria-label="对话标题" value={titleDraft} maxLength={120} onChange={event => setTitleDraft(event.target.value)} onKeyDown={event => { if (event.key === 'Enter') void saveTitle(); }} /><Button size="sm" onClick={() => void saveTitle()}>保存</Button></div>
          : <><h2>{active?.title ?? '和你的知识对话'}</h2><p>{active ? `索引 ${active.index_version.slice(0, 12)} · ${active.turns.length} 轮问答` : '基于官方 GraphRAG 索引提问并核查来源'}</p></>}</div>
        <div className="wb-chat-tools">{active && <>
          <Button variant="ghost" size="sm" onClick={() => { setTitleDraft(active.title); setRenaming(true); }} aria-label="重命名对话"><Pencil /></Button>
          <Button variant="ghost" size="sm" onClick={downloadConversation} aria-label="导出对话"><Download /></Button>
          <Button variant="ghost" size="sm" onClick={() => void removeConversation()} aria-label="删除对话"><Trash2 /></Button>
        </>}<Button variant="outline" size="sm" className="wb-drawer-only" onClick={() => setEvidenceOpen(true)}><BookOpen />来源</Button></div>
      </header>
      {stale && <div className="wb-chat-banner" role="status"><CircleAlert />此对话使用旧索引；回答仍可阅读。新问题请新建对话。</div>}
      {active && related.length > 0 && <div className="wb-branch-strip"><GitBranch /><span>相关分支</span>{related.map(item => <button key={item.id} onClick={() => void openConversation(item.id)} className={item.id === active.id ? 'is-active' : ''}>{item.title}</button>)}</div>}
      <div className="wb-messages" aria-live="polite">
        {!active?.turns.length && !pending && <div className="wb-welcome"><Network /><h3>从一个问题开始</h3><p>例如：这些资料有哪些共同主题？哪些实体之间存在关联？</p><p>每条回答都可查看官方检索上下文与可映射的原文。</p></div>}
        {active?.turns.map((turn, index) => <article className="wb-message" key={turn.id}>
          <div className="wb-question-row"><p className="wb-question">{turn.question}</p><div className="wb-question-actions">
            <Button variant="ghost" size="sm" aria-label={`编辑问题 ${index + 1}`} disabled={stale || busy} onClick={() => { setEditing(index); setEditText(turn.question); }}><Pencil /></Button>
            <Button variant="ghost" size="sm" aria-label={`重新查询问题 ${index + 1}`} disabled={stale || busy} onClick={() => void branchAndAsk(index, turn.question, turn.method)}><RotateCcw /></Button>
          </div></div>
          {editing === index && <div className="wb-inline-edit"><Textarea aria-label="修改问题" value={editText} maxLength={4000} onChange={event => setEditText(event.target.value)} /><Button size="sm" disabled={!editText.trim()} onClick={() => void branchAndAsk(index, editText, turn.method)}><GitBranch />从此处分支</Button><Button size="sm" variant="ghost" onClick={() => setEditing(null)}>取消</Button></div>}
          <div className="wb-answer"><Markdown remarkPlugins={[remarkGfm]}>{turn.response.answer}</Markdown></div>
          <div className="wb-message-footer"><span>{turn.method.toUpperCase()} · {turn.response.sources.length} 个来源{turn.response.duration_ms != null ? ` · ${(turn.response.duration_ms / 1000).toFixed(1)} 秒` : ''}</span><div>
            <Button variant="ghost" size="sm" onClick={() => void navigator.clipboard.writeText(turn.response.answer)}><Copy />复制</Button>
            <Button variant="ghost" size="sm" onClick={() => { setSelected(turn.response); setEvidenceOpen(true); }}><FileText />查看来源</Button>
          </div></div>
        </article>)}
        {pending && <article className="wb-message"><p className="wb-question">{pending}</p><p className="wb-pending"><Spinner />正在执行官方 GraphRAG 查询…</p></article>}
        <div ref={end} />
      </div>
      {error && <p className="wb-error wb-chat-error" role="alert"><CircleAlert />{error}</p>}
      {active?.summary_text && <details className="wb-summary"><summary>已压缩 {active.summary_through} 轮旧对话 · 查看摘要</summary><p>{active.summary_text}</p></details>}
      {contextState && <p className="wb-context-status">本轮携带 {contextState.included_turns} 轮近期对话{contextState.compressed_turns ? ` · 已压缩 ${contextState.compressed_turns} 轮` : ''}{contextState.compression_error ? ' · 压缩失败，已使用近期对话' : ''}</p>}
      <form className="wb-composer" onSubmit={event => { event.preventDefault(); void runQuestion(question, method); }}>
        <div className="wb-composer-top"><label htmlFor="query-method">查询方式</label><NativeSelect id="query-method" value={method} disabled={busy || stale} onChange={event => setMethod(event.target.value as SearchMethod)}>{methods.map(value => <NativeSelectOption key={value} value={value}>{labels[value]}</NativeSelectOption>)}</NativeSelect></div>
        <p>{hints[method]}</p>
        <Textarea aria-label="输入问题" placeholder={stale ? '此对话属于旧索引，请新建对话' : '输入问题，按 Enter 发送；Shift+Enter 换行'} value={question} maxLength={4000} onChange={event => setQuestion(event.target.value)} disabled={busy || stale} onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void runQuestion(question, method); } }} />
        <div className="wb-composer-actions"><small>当前索引 {graph.revision?.slice(0, 10)}</small>{busy ? <Button type="button" variant="outline" onClick={() => request.current?.abort()}><StopCircle />取消等待</Button> : <Button type="submit" disabled={!question.trim() || stale}><ArrowUp />发送问题</Button>}</div>
      </form>
    </section>

    <aside className={`wb-context ${evidenceOpen ? 'is-open' : ''}`} aria-label="查询来源与上下文">
      <div className="wb-evidence-head"><div><h2>来源与图谱关联</h2><p>检索上下文可供核查，来源不代表答案逐句已核验。</p></div><Button variant="ghost" size="sm" className="wb-drawer-only" onClick={() => setEvidenceOpen(false)} aria-label="关闭来源"><X /></Button></div>
      {selected ? <>
        {selected.synthetic && <p className="wb-notice">合成验证索引，不能作为真实效果成绩。</p>}
        {stale && <p className="wb-notice">旧索引来源链接可能已失效；下方保留当时的原文片段。</p>}
        {selected.sources.map(source => <article className="wb-source" key={source.id}><strong>{source.label}</strong><blockquote>{source.excerpt}</blockquote>{!stale && <a href={serviceUrl(source.url)} target="_blank" rel="noreferrer">查看完整文本块与文档信息</a>}</article>)}
        {!selected.sources.length && <p className="wb-no-source">本次官方上下文没有返回可映射的原文 Sources。可查看原生上下文。</p>}
        {!!selected.node_ids.length && <div className="wb-related-nodes"><h3>相关实体</h3>{selected.node_ids.map(id => <Button key={id} variant="outline" size="sm" disabled={stale} onClick={() => onExplore(id)}><Network />{graph.nodes.find(node => node.id === id)?.title ?? id}</Button>)}</div>}
        <details className="wb-native-context"><summary>官方原生上下文</summary><pre>{JSON.stringify(selected.context, null, 2)}</pre></details>
      </> : <div className="wb-evidence-empty"><FileText /><p>选择一条回答，在这里查看原文、实体和官方上下文。</p></div>}
    </aside>
    {(historyOpen || evidenceOpen) && <button className="wb-drawer-shade" aria-label="关闭侧栏" onClick={() => { setHistoryOpen(false); setEvidenceOpen(false); }} />}
  </div>;
}
