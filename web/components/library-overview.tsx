'use client';
import { useEffect, useRef, useState } from 'react';
import { ArrowUpRight, BookOpen, Plus, Search, X } from 'lucide-react';
import { TaskRequestScope } from '@/lib/task-center';
import { knowledgeRequest, type KnowledgeBase } from '@/lib/knowledge-api';

export function LibraryOverview({ onOpen, onSettings }: { onOpen: (id: string) => void; onSettings?: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const creationScope = useRef(new TaskRequestScope());
  const [libraries, setLibraries] = useState<KnowledgeBase[]>([]);
  const [query, setQuery] = useState('');
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    knowledgeRequest<KnowledgeBase[]>('/knowledge-bases', { signal: controller.signal }).then(rows => { if (!controller.signal.aborted) setLibraries(rows); })
      .catch(e => { if (!controller.signal.aborted) setError(e instanceof Error ? e.message : '无法读取知识库'); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => { controller.abort(); creationScope.current.cancel(); };
  }, []);
  useEffect(() => {
    if (creating) dialog.current?.showModal();
  }, [creating]);
  async function create(event: React.FormEvent) {
    event.preventDefault(); const request = creationScope.current.next(); setBusy(true); setError('');
    try {
      const library = await knowledgeRequest<KnowledgeBase>('/knowledge-bases', { method: 'POST', body: JSON.stringify({ name: name.trim() }) });
      if (request.isCurrent()) onOpen(library.id);
    } catch(e) { if (request.isCurrent()) setError(e instanceof Error ? e.message : '创建失败，请重试'); }
    finally { if (request.isCurrent()) setBusy(false); }
  }
  const visible = libraries.filter(library => library.name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  return <section className="product-libraries">
    <div className="product-page-heading"><div><span className="product-eyebrow">你的知识空间</span><h1>让资料有序，让答案有据。</h1><p>集中管理文档，在熟悉的资料中查找答案。</p></div><button className="product-primary" onClick={() => setCreating(true)}><Plus size={18}/>新建知识库</button></div>
    <aside className="product-first-use" aria-label="知识库使用步骤"><strong>从配置到有来源的回答</strong><p>配置模型与密钥并确认服务已应用 → 创建知识库 → 上传并检查解析结果 → 准备并发布问答资料 → 提问并打开来源。</p>{onSettings?<button onClick={onSettings}>配置模型与密钥</button>:<small>模型与密钥由系统管理员配置。</small>}</aside>
    <label className="product-search"><Search size={18}/><input aria-label="查找知识库" placeholder="查找知识库" value={query} onChange={e => setQuery(e.target.value)}/></label>
    {error && <p className="km-error" role="alert">{error}</p>}
    {loading ? <p role="status">正在读取知识库…</p> : visible.length ? <div className="product-library-grid">{visible.map(library => <button className="product-library-card" key={library.id} onClick={() => onOpen(library.id)}><span className="product-library-icon"><BookOpen/></span><span className="product-role">{{admin:'管理员',editor:'编辑者',reader:'阅读者'}[library.role]}</span><h2>{library.name}</h2><p>查看资料与来源</p><span className="product-library-open">打开知识库 <ArrowUpRight size={18}/></span></button>)}</div> : <div className="product-empty"><BookOpen/><h2>{query ? '没有找到相关知识库' : '从第一份资料开始'}</h2><p>{query ? '试试其他名称。' : '创建知识库 → 上传并解析文档 → 准备并发布问答资料 → 开始提问。仅完成解析的文档仍不能用于问答。'}</p>{!query && <button className="product-primary" onClick={() => setCreating(true)}>创建知识库</button>}</div>}
    {creating && <div className="product-modal-backdrop" onKeyDown={e => {if (e.key === 'Escape' && !busy) setCreating(false);}}><dialog ref={dialog} onCancel={event => {event.preventDefault();if (!busy) setCreating(false);}} aria-labelledby="library-dialog-title" className="product-modal"><form onSubmit={e => void create(e)}><div className="product-modal-heading"><h2 id="library-dialog-title">新建知识库</h2><button type="button" aria-label="关闭" disabled={busy} onClick={() => setCreating(false)}><X/></button></div><label>知识库名称<input autoFocus required maxLength={120} value={name} placeholder="例如：产品与使用指南" onChange={e => setName(e.target.value)}/></label><p>创建后即可添加资料和管理成员。</p>{error && <p role="alert" className="km-error">{error}</p>}<div className="product-modal-actions"><button type="button" disabled={busy} onClick={() => setCreating(false)}>取消</button><button className="product-primary" disabled={busy || !name.trim()} type="submit">{busy ? '正在创建…' : '创建知识库'}</button></div></form></dialog></div>}
  </section>;
}
