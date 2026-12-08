'use client';

import { useEffect, useRef, useState } from 'react';
import { BookOpen, FileText, LogOut, Plus, RefreshCw, Upload, Users } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { KnowledgePublication } from '@/components/knowledge-publication';
import type { ProductLocation } from '@/lib/product-navigation';
import { serviceUrl } from '@/lib/service';
import { documentStatus, jobStatus, KnowledgeApiError, knowledgeRequest as api, type Account, type BlockPreview, type DocumentVersion, type IngestionJob, type KnowledgeBase, type ManagedDocument, type Member } from '@/lib/knowledge-api';

type DocumentPage = { items: ManagedDocument[]; total: number };
type LegacyArchive = { id: string; payload: { title: string; turns: { id: string; question: string; response_json: string }[] } };
const errorText = (error: unknown) => error instanceof Error ? error.message : '操作失败，请重试';

export function KnowledgeManager({ initialKbId = "", onBack, onNavigate }: { initialKbId?: string; onBack?: () => void; onNavigate?: (location:ProductLocation) => void } = {}) {
  const [account, setAccount] = useState<Account | null>(null);
  const [checking, setChecking] = useState(true);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [bases, setBases] = useState<KnowledgeBase[]>([]);
  const [kbId, setKbId] = useState(initialKbId);
  const [kbName, setKbName] = useState('');
  const [page, setPage] = useState<DocumentPage>({ items: [], total: 0 });
  const [offset, setOffset] = useState(0);
  const [preview, setPreview] = useState<BlockPreview | null>(null);
  const [previewOffset, setPreviewOffset] = useState(0);
  const [versions, setVersions] = useState<DocumentVersion[]>([]);
  const [selected, setSelected] = useState<ManagedDocument | null>(null);
  const [job, setJob] = useState<IngestionJob | null>(null);
  const [members, setMembers] = useState<Member[] | null>(null);
  const [memberEmail, setMemberEmail] = useState('');
  const [memberRole, setMemberRole] = useState<KnowledgeBase['role']>('reader');
  const [archives, setArchives] = useState<LegacyArchive[] | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const uploadInput = useRef<HTMLInputElement | null>(null);
  const versionInput = useRef<HTMLInputElement | null>(null);
  const scope = useRef('');
  scope.current = kbId;
  const kb = bases.find(row => row.id === kbId);
  const canWrite = kb && kb.role !== 'reader';

  function handleError(issue: unknown) {
    setError(errorText(issue));
    if (issue instanceof KnowledgeApiError && issue.status === 401) {
      setAccount(null); setBases([]); setKbId(''); setPreview(null); setPage({ items: [], total: 0 }); setArchives(null); setSelected(null); setJob(null); setVersions([]); setMembers(null);
    }
  }
  useEffect(() => {
    const controller = new AbortController();
    api<Account>('/session', { signal: controller.signal }).then(setAccount).catch(issue => {
      if (!controller.signal.aborted && !(issue instanceof KnowledgeApiError && issue.status === 401)) setError(errorText(issue));
    }).finally(() => { if (!controller.signal.aborted) setChecking(false); });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    if (!account) return;
    const controller = new AbortController();
    api<KnowledgeBase[]>('/knowledge-bases', { signal: controller.signal }).then(rows => {
      setBases(rows); setKbId(value => rows.some(row => row.id === value) ? value : (rows[0]?.id ?? ''));
    }).catch(issue => { if (!controller.signal.aborted) handleError(issue); });
    return () => controller.abort();
  }, [account, refreshKey]);
  useEffect(() => {
    if (!account || !kbId) return;
    const controller = new AbortController();
    let pending = false;
    const refresh = async () => {
      if (pending) return;
      pending = true;
      try {
        const next = await api<DocumentPage>(`/knowledge-bases/${kbId}/documents?offset=${offset}&limit=20`, { signal: controller.signal });
        if (!controller.signal.aborted) setPage(next);
        if (selected) {
          const current = await api<IngestionJob>(`/jobs/${selected.job.id}`, { signal: controller.signal });
          if (!controller.signal.aborted) setJob(current);
        }
      } catch (issue) {
        if (!controller.signal.aborted) {
          handleError(issue);
          if (issue instanceof KnowledgeApiError && [403, 404].includes(issue.status)) {
            setPage({ items: [], total: 0 }); setPreview(null); setSelected(null); setVersions([]); setMembers(null);
          }
        }
      } finally { pending = false; }
    };
    void refresh();
    const timer = setInterval(() => void refresh(), 2500);
    return () => { controller.abort(); clearInterval(timer); };
  }, [account, kbId, offset, selected, refreshKey]);

  async function action(run: () => Promise<void>) {
    setBusy(true); setError(''); setNotice('');
    try { await run(); } catch (issue) { handleError(issue); } finally { setBusy(false); }
  }
  async function login(event: React.FormEvent) {
    event.preventDefault();
    await action(async () => {
      const next = await api<Account>('/session', { method: 'POST', body: JSON.stringify({ email, password }) });
      setPassword(''); setAccount(next);
    });
  }
  function changeKB(id: string) {
    setKbId(id); setOffset(0); setPage({ items: [], total: 0 }); setSelected(null); setPreview(null); setJob(null); setVersions([]); setMembers(null); setNotice(''); setError('');
  }
  async function upload(file?: File, documentId?: string) {
    if (!file) return;
    await action(async () => {
      const requestedKB = kbId;
      const body = new FormData(); body.append('file', file);
      const result = await api<{ duplicate: boolean; job_id: string }>(documentId ? `/documents/${documentId}/versions` : `/knowledge-bases/${kbId}/documents`, { method: 'POST', body });
      if (scope.current !== requestedKB) return;
      setNotice(result.duplicate ? '相同文件已存在，已返回原任务。' : '已保存原件，后台任务已排队。解析完成后可预览内容。');
      if (documentId) { setSelected(null); setPreview(null); setVersions([]); setJob(null); }
      setRefreshKey(value => value + 1);
    });
  }
  async function openDocument(document: ManagedDocument) {
    await action(async () => {
      const requestedKB = kbId;
      const [blocks, history, current] = await Promise.all([
        api<BlockPreview>(`/document-versions/${document.version.id}/blocks`),
        api<DocumentVersion[]>(`/documents/${document.id}/versions`),
        api<IngestionJob>(`/jobs/${document.job.id}`),
      ]);
      if (scope.current !== requestedKB) return;
      setSelected(document); setPreview(blocks); setPreviewOffset(0); setVersions(history); setJob(current);
    });
  }
  async function loadBlocks(versionId: string, nextOffset = 0) {
    const requestedKB = kbId;
    const next = await api<BlockPreview>(`/document-versions/${versionId}/blocks?offset=${nextOffset}&limit=50`);
    if (scope.current === requestedKB) { setPreview(next); setPreviewOffset(nextOffset); }
  }
  async function refreshMembers() { setMembers(await api<Member[]>(`/knowledge-bases/${kbId}/members`)); }

  if (checking) return <section className="km-login"><p role="status">正在检查登录状态…</p></section>;
  if (!account) return <section className="km-login"><BookOpen /><h1>企业知识中心</h1><p>管理资料、追踪解析进度，保留每一份原件与版本。</p>
    <form onSubmit={event => void login(event)}>
      <label>邮箱<input type="email" autoComplete="username" value={email} onChange={e => setEmail(e.target.value)} required /></label>
      <label>密码<input type="password" autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} required /></label>
      <Button disabled={busy} type="submit">{busy ? '登录中…' : '登录知识中心'}</Button>
    </form>{error && <p className="km-error" role="alert">{error}</p>}<small>首次使用请由本机管理员创建账号。</small></section>;

  return <section className="km-manager">
    <div className="wb-surface-heading"><div>{onBack && <button className="product-back" onClick={onBack}>← 全部知识库</button>}<h1>{kb?.name ?? "知识库"}</h1><p>上传资料，检查解析结果，追踪每次修订。</p></div>
      <div className="wb-actions"><span className="km-account">{account.email}</span><Button variant="outline" disabled={busy} onClick={() => void action(async () => { await api('/session', { method: 'DELETE' }); setAccount(null); changeKB(''); setArchives(null); })}><LogOut />退出</Button></div>
    </div>
    {error && <p className="km-error" role="alert">{error}</p>}{notice && <p className="km-notice" role="status">{notice}</p>}
    <div className="km-toolbar">
      <label>当前知识库<select aria-label="当前知识库" value={kbId} disabled={busy} onChange={e => changeKB(e.target.value)}>{!bases.length && <option value="">请创建知识库</option>}{bases.map(row => <option key={row.id} value={row.id}>{row.name} · {({ admin: '管理员', editor: '编辑者', reader: '阅读者' })[row.role]}</option>)}</select></label>
      <form onSubmit={e => { e.preventDefault(); void action(async () => { const next = await api<KnowledgeBase>('/knowledge-bases', { method: 'POST', body: JSON.stringify({ name: kbName }) }); setBases(rows => [...rows, next]); changeKB(next.id); setKbName(''); }); }}>
        <input aria-label="新知识库名称" placeholder="新知识库名称" value={kbName} maxLength={120} onChange={e => setKbName(e.target.value)} required /><Button type="submit" variant="outline" disabled={busy || !kbName.trim()}><Plus />创建</Button>
      </form>
      {kb?.role === 'admin' && <Button variant="outline" disabled={busy} onClick={() => void action(refreshMembers)}><Users />成员</Button>}
      <Button variant="outline" disabled={busy} onClick={() => setRefreshKey(value => value + 1)} aria-label="刷新文档"><RefreshCw /></Button>
    </div>
    {members && <section className="km-members"><div className="km-panel-heading"><h2>知识库成员</h2><Button variant="ghost" onClick={() => setMembers(null)}>收起</Button></div>
      <form onSubmit={e => { e.preventDefault(); void action(async () => { await api(`/knowledge-bases/${kbId}/members`, { method: 'PUT', body: JSON.stringify({ email: memberEmail, role: memberRole }) }); await refreshMembers(); setMemberEmail(''); }); }}>
        <input type="email" placeholder="已创建账号的邮箱" aria-label="成员邮箱" value={memberEmail} onChange={e => setMemberEmail(e.target.value)} required /><select aria-label="成员角色" value={memberRole} onChange={e => setMemberRole(e.target.value as KnowledgeBase['role'])}><option value="reader">阅读者</option><option value="editor">编辑者</option><option value="admin">管理员</option></select><Button type="submit" disabled={busy}>添加 / 更新</Button>
      </form>
      {members.map(member => <div className="km-member" key={member.user_id}><span>{member.email}</span><span>{({ reader: '阅读者', editor: '编辑者', admin: '管理员' })[member.role]}</span><Button variant="ghost" disabled={busy} onClick={() => void action(async () => { await api(`/knowledge-bases/${kbId}/members/${member.user_id}`, { method: 'DELETE' }); await refreshMembers(); })}>撤销访问</Button></div>)}
    </section>}
    {kbId && <KnowledgePublication key={kbId} kbId={kbId} canWrite={!!canWrite} onNavigate={onNavigate} onPublished={() => setRefreshKey(value => value + 1)}/>}
    <div className="km-layout"><section className="km-documents">
      <div className="km-panel-heading"><div><h2>资料文档 <small>{page.total}</small></h2><p>支持 TXT、Markdown、CSV、PDF、PNG/JPEG/WebP 和 DOCX/XLSX/PPTX；图像/OCR 缺失时显示部分解析状态。</p></div><Button disabled={busy || !canWrite} onClick={() => uploadInput.current?.click()}><Upload />上传资料</Button></div>
      <input ref={uploadInput} type="file" accept=".txt,.md,.markdown,.csv,.pdf,.png,.jpg,.jpeg,.webp,.docx,.xlsx,.pptx" hidden onChange={e => { void upload(e.target.files?.[0]); e.target.value = ''; }} />
      <input ref={versionInput} type="file" accept=".txt,.md,.markdown,.csv,.pdf,.png,.jpg,.jpeg,.webp,.docx,.xlsx,.pptx" hidden onChange={e => { void upload(e.target.files?.[0], selected?.id); e.target.value = ''; }} />
      {!kbId ? <div className="km-empty"><BookOpen /><h3>创建第一个知识库</h3><p>按产品、团队或主题组织资料，并为成员分配访问权限。</p></div> : !page.items.length ? <div className="km-empty"><FileText /><h3>还没有资料</h3><p>上传说明文档或操作手册，开始建立知识库。</p></div> : <div className="km-table-scroll"><table className="km-table"><thead><tr><th>文档</th><th>版本 / 大小</th><th>处理状态</th><th>操作</th></tr></thead><tbody>{page.items.map(document => <tr key={document.id} className={selected?.id === document.id ? 'is-selected' : ''}>
        <td><strong>{document.name}</strong><small>{document.version.sha256.slice(0, 12)}</small></td><td>v{document.version.number}<small>{Math.max(1, Math.round(document.version.byte_size / 1024))} KiB</small></td><td><span className={`km-status km-${document.version.status}`}>{document.query_ready ? "已发布 · 可问答" : documentStatus[document.version.status] ?? document.version.status}</span></td><td><Button variant="ghost" disabled={busy} onClick={() => void openDocument(document)}>查看</Button></td>
      </tr>)}</tbody></table></div>}
      {page.total > 20 && <div className="km-pagination"><Button variant="outline" disabled={offset === 0} onClick={() => setOffset(value => value - 20)}>上一页</Button><span>{offset + 1}–{Math.min(offset + 20, page.total)} / {page.total}</span><Button variant="outline" disabled={offset + 20 >= page.total} onClick={() => setOffset(value => value + 20)}>下一页</Button></div>}
      <p className="km-stage-note">解析完成后，点击上方“准备问答资料”或“更新问答资料”。发布完成后才可用于回答。</p>
    </section><aside className="km-detail">
      {!selected || !preview ? <div className="km-empty"><FileText /><h3>查看原件与解析结果</h3><p>选择一份资料，查看版本、任务尝试记录和原文件行号。</p></div> : <>
        <div className="km-panel-heading"><h2>{selected.name}</h2></div>
        <div className="km-detail-actions"><select aria-label="文档版本" value={preview.version.id} onChange={e => void action(() => loadBlocks(e.target.value))}>{versions.map(version => <option key={version.id} value={version.id}>v{version.number} · {documentStatus[version.status] ?? version.status}</option>)}</select>
          <a className="km-download" href={serviceUrl(`/api/document-versions/${preview.version.id}/original`)}>下载原件</a>
          {canWrite && <Button variant="outline" disabled={busy} onClick={() => versionInput.current?.click()}>上传修订版</Button>}
        </div>
        {job && <section className="km-job"><h3>最新版本任务 · {jobStatus[job.status] ?? job.status}</h3><p>阶段：{job.stage} · 已尝试 {job.attempt_count} 次{job.pending_delivery && ' · 等待消息投递'}{job.cancel_requested && job.status === 'running' && ' · 已请求取消，等待阶段结束'}</p><code>{job.id}</code>
          {job.error_message && <p className="km-error">{job.error_message}</p>}
          <div className="wb-actions">{canWrite && ['failed', 'cancelled'].includes(job.status) && <Button variant="outline" disabled={busy} onClick={() => void action(async () => { await api(`/jobs/${job.id}/retry`, { method: 'POST' }); setRefreshKey(v => v + 1); })}>重试任务</Button>}
          {canWrite && ['queued', 'running'].includes(job.status) && <Button variant="outline" disabled={busy || job.cancel_requested} onClick={() => void action(async () => { await api(`/jobs/${job.id}/cancel`, { method: 'POST' }); setRefreshKey(v => v + 1); })}>取消解析</Button>}</div>
          {job.attempts?.map(attempt => <p className="km-attempt" key={attempt.number}>第 {attempt.number} 次：{jobStatus[attempt.status] ?? attempt.status}{attempt.error_code && ` · ${attempt.error_code}`}</p>)}
        </section>}
        <div className="km-panel-heading"><h3>解析预览 · {preview.total} 块 / {preview.chunk_count} 分块</h3><Button variant="ghost" disabled={busy} onClick={() => void action(() => loadBlocks(preview.version.id, previewOffset))}>刷新预览</Button></div>
        <div className="km-blocks">{preview.items.map(block => <article key={block.id}><div><span>{block.kind}</span><span>{block.locator.page ? `原件第 ${block.locator.page} 页 · ${block.locator.bbox?.map(x => x.toFixed(1)).join(", ")}` : block.locator.row_start ? `表格第 ${block.locator.row_start} 行（含表头）` : block.locator.line_start ? `原件第 ${block.locator.line_start}–${block.locator.line_end} 行` : "原件定位不可用"}</span></div>{block.quality_status === 'reading_order_unverified' && <small>来自 PDF 文本层；阅读顺序尚未核验，请对照原件。</small>}{block.quality_status === 'structure_unverified' && <small>保留 Markdown 表格原文，单元格结构尚未核验</small>}<pre>{block.text}</pre></article>)}{!preview.items.length && <p>还没有解析内容，可查看上方任务状态。</p>}</div>
        {preview.total > 50 && <div className="km-pagination"><Button disabled={busy || previewOffset === 0} variant="outline" onClick={() => void action(() => loadBlocks(preview.version.id, previewOffset - 50))}>上一页</Button><span>{previewOffset + 1} / {preview.total}</span><Button disabled={busy || previewOffset + 50 >= preview.total} variant="outline" onClick={() => void action(() => loadBlocks(preview.version.id, previewOffset + 50))}>下一页</Button></div>}
        {canWrite && <Button variant="outline" className="km-delete" disabled={busy} onClick={() => { if (window.confirm(`删除“${selected.name}”及所有版本？提交后将立即停止访问，并在后台清理原件。`)) void action(async () => { await api(`/documents/${selected.id}`, { method: 'DELETE' }); setSelected(null); setPreview(null); setRefreshKey(v => v + 1); setNotice('文档已删除，原件与内容正在后台清理。'); }); }}>删除文档及全部版本</Button>}
      </>}
    </aside></div>
    <section className="km-archives"><Button variant="ghost" disabled={busy} onClick={() => void action(async () => setArchives(await api<LegacyArchive[]>('/legacy/conversations')))}>查看导入的历史会话</Button>{archives && <><p>历史来源没有映射到新索引，引用均标记为不可用。</p>{archives.length === 0 && <small>尚未导入历史会话。</small>}{archives.map(archive => <details key={archive.id}><summary>{archive.payload.title} · {archive.payload.turns.length} 轮</summary>{archive.payload.turns.map(turn => <article key={turn.id}><strong>{turn.question}</strong><pre>{(() => { try { const data = JSON.parse(turn.response_json); return data.answer ?? data.response ?? JSON.stringify(data); } catch { return turn.response_json; } })()}</pre></article>)}</details>)}</>}</section>
  </section>;
}
