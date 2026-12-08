'use client';
import { useEffect, useMemo, useRef, useState } from 'react';
import { BookOpen, Database, FileText, MessageSquare, Network, RefreshCw } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { KnowledgeGraphExplorer } from '@/components/knowledge-graph-explorer';
import { CollectionBrowser } from '@/components/collection-browser';
import { EvaluationWorkspace } from '@/components/evaluation-workspace';
import { EnterpriseGraph } from '@/components/enterprise-graph';
import { EnterpriseRag } from '@/components/enterprise-rag';
import { KnowledgeManager } from '@/components/knowledge-manager';
import { QueryWorkspace } from '@/components/query-workspace';
import { emptyResourceGraph } from '@/lib/graph-view';
import { filterCommunity } from '@/lib/mainline';
import { graphClusterColors } from '@/lib/graph-cluster-colors';
import { readService, setIndexVersion, type ServiceHealth } from '@/lib/service';
import type { GraphPayload } from '@/lib/rag-types';

type Surface = 'knowledge' | 'graph' | 'communities' | 'chat' | 'database';
const navigation = [
  { id: 'knowledge' as const, label: '知识管理', hint: '文档、版本与任务', icon: FileText },
  { id: 'graph' as const, label: '知识图谱', hint: '实体、关系与原文', icon: Network },
  { id: 'communities' as const, label: '社区与报告', hint: '层次结构与主题', icon: BookOpen },
  { id: 'chat' as const, label: '智能问答', hint: '检索、回答与原文诊断', icon: MessageSquare },
  { id: 'database' as const, label: '索引数据', hint: '浏览官方六张表', icon: Database },
];
const collections = { documents: '文档', text_units: '文本块', entities: '实体', relationships: '关系', communities: '社区', community_reports: '社区报告' };
const identity = (value: string) => value;
const sameType = (value: string, target: string) => value === target;

export function LegacyWorkbench() {
  const [surface, setSurface] = useState<Surface>('knowledge');
  const [health, setHealth] = useState<ServiceHealth | null>(null);
  const [graph, setGraph] = useState<GraphPayload>(emptyResourceGraph);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(true);
  const [community, setCommunity] = useState<number | null>(null);
  const [collection, setCollection] = useState<keyof typeof collections>('entities');
  const [focus, setFocus] = useState('');
  const request = useRef<AbortController | null>(null);
  const colors = useMemo(() => graphClusterColors(graph), [graph]);
  const visible = useMemo(() => filterCommunity(graph, community), [graph, community]);
  async function refresh() {
    request.current?.abort(); const controller = new AbortController(); request.current = controller;
    setBusy(true); setError(''); setIndexVersion(undefined);
    try {
      const state = await readService<ServiceHealth>('/api/health', controller.signal);
      if (controller.signal.aborted) return;
      setHealth(state);
      if (state.index_ready) {
        const next = await readService<GraphPayload>(`/api/graph?index_version=${encodeURIComponent(state.index_version ?? '')}`, controller.signal);
        if (controller.signal.aborted) return;
        setGraph(next); setCommunity(null); setFocus(''); setIndexVersion(next.revision);
      } else { setGraph(emptyResourceGraph); setCommunity(null); }
    } catch (issue) {
      if (!controller.signal.aborted) setError(issue instanceof Error ? issue.message : '无法连接工作台服务');
    } finally { if (!controller.signal.aborted) setBusy(false); }
  }
  useEffect(() => { void refresh(); return () => request.current?.abort(); }, []);
  const ready = health?.index_ready && !error;
  return <div className="workbench">
    <header className="workbench-header"><div className="workbench-header-inner">
      <div className="workbench-brand"><Network /><div><p>TraceGraph Workbench</p><small>KNOWLEDGE GRAPH · COMMUNITIES · EVIDENCE</small></div></div>
      <nav className="workbench-nav" aria-label="主导航">{navigation.map(item => <button key={item.id} className={surface === item.id ? 'is-active' : ''} aria-current={surface === item.id ? 'page' : undefined} onClick={() => setSurface(item.id)}><item.icon /><span><strong>{item.id === "database" && health?.mode === "enterprise" ? "效果验证" : item.label}</strong><small>{item.id === "database" && health?.mode === "enterprise" ? "标注、回放与策略运行" : item.hint}</small></span></button>)}</nav>
      <button className="workbench-service" disabled={busy} onClick={() => void refresh()}><RefreshCw className={busy ? 'spin' : ''} /><span>{busy ? '读取索引中' : '刷新索引'}</span></button>
    </div></header>
    <div className="wb-status-strip"><span className={`wb-status-dot ${ready ? 'is-ready' : ''}`} /><strong>{health?.mode === 'enterprise' ? '企业知识检索 · 问答按知识库发布' : ready ? '兼容索引已连接' : busy ? '正在连接' : '兼容索引未连接'}</strong>
      {ready && <><span>{graph.stats.documents} 文档</span><span>{graph.nodes.length} 实体</span><span>{graph.edges.length} 关系</span><span>{graph.communities?.length ?? 0} 社区</span><code>{graph.revision?.slice(0, 10)}</code></>}
      {graph.synthetic && <strong className="wb-fixture-label">合成验证数据 · 非真实质量成绩</strong>}
    </div>
    <main className="wb-main">
      {surface === 'knowledge' ? <KnowledgeManager /> : surface === 'chat' && health?.mode === 'enterprise' ? <EnterpriseRag /> : surface === 'graph' && health?.mode === 'enterprise' ? <EnterpriseGraph /> : surface === 'database' && health?.mode === 'enterprise' ? <EvaluationWorkspace /> : error ? <section className="wb-empty" role="alert"><Network /><h1>连接未完成</h1><p>{error}</p><Button onClick={() => void refresh()}>重新连接</Button></section> : !ready && health?.mode === 'enterprise' ? <section className="wb-empty"><Network /><h1>图谱与问答建设中</h1><p>你可以先在知识管理中上传资料、追踪解析任务并检查原文。资料完成索引发布后，将开放图谱与问答。</p><Button onClick={() => setSurface('knowledge')}>管理知识库</Button></section> : !ready ? <section className="wb-empty"><Network /><h1>{busy ? '正在读取 GraphRAG 索引' : '连接你的第一个知识图谱'}</h1><p>{health?.detail ?? '启动工作台服务后，这里会显示官方图谱和社区。'}</p><div className="wb-start-steps"><p>1. 初始化资料目录，并在 settings.yaml 中配置模型。</p><p>2. 将文本放入 input/，使用官方 CLI 完成索引。</p><p>3. 点击右上角“刷新索引”。</p><code>bash scripts/workbench.sh init</code><code>bash scripts/workbench.sh index</code></div></section> : <>
        {surface === 'graph' && <><div className="wb-surface-heading"><div><h1>知识图谱</h1><p>浏览官方实体和关系，沿关联查看原文文本块。</p></div><label>社区范围<select aria-label="社区范围" value={community ?? ''} onChange={event => { setCommunity(event.target.value === '' ? null : Number(event.target.value)); setFocus(''); }}><option value="">全部社区</option>{graph.communities?.map(row => <option key={row.id} value={row.community}>L{row.level} · {row.title ?? `社区 ${row.community}`}</option>)}</select></label></div>
          <KnowledgeGraphExplorer key={`${graph.revision}:${community}:${focus}`} graph={visible} initialNodeId={focus} classFilter={null} matchesClass={sameType} label={identity} color={colors.typeColor} onSelectNode={() => {}} />
        </>}
        {surface === 'communities' && <section className="wb-data-surface"><div className="wb-surface-heading"><div><h1>社区与报告</h1><p>Leiden 层次社区及官方生成的主题报告。报告内容属于派生摘要。</p></div><div className="wb-actions"><Button variant="outline" onClick={() => setCollection('communities')}>社区成员</Button><Button variant="outline" onClick={() => setCollection('community_reports')}>社区报告</Button></div></div><CollectionBrowser key={`${graph.revision}:${collection}`} collection={collection === 'communities' ? 'communities' : 'community_reports'} label={collection === 'communities' ? '层次社区' : '社区报告'} sourceLabel="官方 GraphRAG 索引" onClose={() => setSurface('graph')} /></section>}
        <div hidden={surface !== 'chat'}><QueryWorkspace key={graph.revision} graph={graph} onExplore={id => { setFocus(id); setCommunity(null); setSurface('graph'); }} /></div>
        {surface === 'database' && <section className="wb-data-surface"><div className="wb-surface-heading"><div><h1>索引数据</h1><p>直接浏览当前官方输出表，支持搜索和分页。</p></div><label>数据表<select aria-label="数据表" value={collection} onChange={event => setCollection(event.target.value as keyof typeof collections)}>{Object.entries(collections).map(([id, label]) => <option key={id} value={id}>{label} · {health?.counts?.[id] ?? 0}</option>)}</select></label></div><CollectionBrowser key={`${graph.revision}:${collection}`} collection={collection} label={collections[collection]} sourceLabel="官方 GraphRAG 索引" onClose={() => setSurface('graph')} /></section>}
      </>}
    </main><footer className="wb-footer"><FileText />基于 Microsoft GraphRAG 3.3.0 · 企业知识管理改造中</footer>
  </div>;
}
