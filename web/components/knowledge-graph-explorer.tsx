'use client';
// oxlint-disable jsx-a11y/prefer-tag-over-role -- Interactive SVG nodes and relationship paths.
import { useMemo, useState } from 'react';
import { ArrowLeft, ArrowRight, Boxes, ChevronLeft, ChevronRight, FileText, Focus, GitBranch, Network, Search, X } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select';
import { GlobalKnowledgeNetwork } from '@/components/global-knowledge-network';
import { NetworkCanvas } from '@/components/knowledge-network-canvas';
import { GraphViewport } from '@/components/graph-viewport';
import { graphClusterColors } from '@/lib/graph-cluster-colors';
import { indexGraph, initialFocus, neighborhood } from '@/lib/graph-exploration';
import type { GraphEdge, GraphNode, GraphPayload } from '@/lib/rag-types';
import { serviceUrl } from '@/lib/service';


const relations = new Map<string, string>();
const relationLabel = (e: GraphEdge) => relations.get(e.predicate ?? '') ?? e.predicate ?? e.description;
const scopeLabels: Record<string, string> = {};


export function KnowledgeGraphExplorer({ graph, initialNodeId, classFilter, matchesClass, label, color, onSelectNode, loading = false }: {
  graph: GraphPayload; initialNodeId?: string; classFilter: string | null; matchesClass: (type: string, target: string) => boolean;
  label: (type: string) => string; color: (type: string) => string; onSelectNode: (node: GraphNode) => void; loading?: boolean;
}) {
  const clusterColors = useMemo(() => graphClusterColors(graph), [graph]);
  const index = useMemo(() => indexGraph(graph), [graph]);
  const candidates = useMemo(() => classFilter ? graph.nodes.filter((n) => matchesClass(n.type, classFilter)) : graph.nodes, [graph.nodes, classFilter, matchesClass]);
  const [anchor, setAnchor] = useState(initialNodeId && candidates.some((n) => n.id === initialNodeId) ? initialNodeId : initialFocus(candidates)?.id ?? '');
  const [selected, setSelected] = useState(initialNodeId ?? ''), [edgeSelected, setEdgeSelected] = useState('');
  const [query, setQuery] = useState(''), [type, setType] = useState(''), [predicate, setPredicate] = useState('');
  const [depth, setDepth] = useState(1), [mode, setMode] = useState<'global' | 'network' | 'overview'>(initialNodeId ? 'network' : 'global');
  const [page, setPage] = useState(0), [overviewPage, setOverviewPage] = useState(0), [labels, setLabels] = useState(true);
  const [typeFamily, setTypeFamily] = useState('');
  const [aggregateMembers, setAggregateMembers] = useState<string[]>([]);
  const [history, setHistory] = useState<string[]>([]), [layoutVersion, setLayoutVersion] = useState(0);
  const paths = useMemo(() => {
    const values = new Map<string, string[]>();
    graph.nodes.forEach((n) => n.evidence?.forEach((v) => { if (!(values.get(n.id) ?? []).includes(v.source_path)) values.set(n.id, [...(values.get(n.id) ?? []), v.source_path]); }));
    graph.edges.forEach((e) => e.evidence?.forEach((v) => { for (const id of [e.source, e.target]) if (!(values.get(id) ?? []).includes(v.source_path)) values.set(id, [...(values.get(id) ?? []), v.source_path]); }));
    return values;
  }, [graph.edges, graph.nodes]);
  const results = useMemo(() => candidates.filter((n) => (!typeFamily || matchesClass(n.type, typeFamily)) && (!type || n.type === type) && `${n.title} ${n.original_title ?? ''} ${label(n.type)} ${n.type} ${(paths.get(n.id) ?? []).join(' ')}`.toLowerCase().includes(query.trim().toLowerCase())), [candidates, type, query, label, paths, typeFamily, matchesClass]);
  const resultPages = Math.max(1, Math.ceil(results.length / 30)), currentPage = Math.min(page, resultPages - 1);
  const view = useMemo(() => neighborhood(graph, index, anchor, depth, predicate), [graph, index, anchor, depth, predicate]);
  const selectedNode = index.nodes.get(selected), selectedEdge = graph.edges.find((e) => e.id === edgeSelected);
  const selectedEdges = index.adjacency.get(selected) ?? [];
  const groups = useMemo(() => { const matching = new Set(results.map((n) => n.id)); return index.components.filter((c) => c.nodes.some((n) => matching.has(n.id))); }, [index, results]);
  const groupPages = Math.max(1, Math.ceil(groups.length / 12)), groupPage = Math.min(overviewPage, groupPages - 1);
  function focus(id: string) { if (!index.nodes.has(id)) return; if (id !== anchor) setHistory((h) => [...h.slice(-19), anchor]); setAnchor(id); setSelected(id); setEdgeSelected(''); setAggregateMembers([]); setMode('network'); setDepth(1); onSelectNode(index.nodes.get(id)!); }
  function select(id: string) { setAggregateMembers([]); setSelected(id); setEdgeSelected(''); onSelectNode(index.nodes.get(id)!); }
  const predicates = [...new Set(graph.edges.map((e) => e.predicate ?? e.description))].sort();
  return <section className="kg-explorer" aria-label="知识图谱探索工作台">
    <aside className="kg-find-panel">
      <div className="kg-panel-heading"><Search size={17} /><strong>查找实体</strong><span>{graph.nodes.length.toLocaleString()}</span></div>
      <div className="kg-find-controls"><div className="kg-search"><Search size={16} /><Input aria-label="搜索实体、类型或来源" placeholder="实体名称、类型、来源…" value={query} onChange={(e) => { setQuery(e.target.value); setPage(0); setOverviewPage(0); }} />{query && <button aria-label="清除实体搜索" onClick={() => setQuery('')}><X size={14} /></button>}</div>
        <NativeSelect aria-label="筛选实体类型" value={type} onChange={(e) => { setType(e.target.value); setTypeFamily(''); setPage(0); }}><NativeSelectOption value="">全部实体类型</NativeSelectOption>{[...new Set(candidates.map((n) => n.type))].sort().map((t) => <NativeSelectOption key={t} value={t}>{label(t)}</NativeSelectOption>)}</NativeSelect>
        {typeFamily && <button className="kg-family-filter" onClick={() => setTypeFamily('')}>分类浏览：{label(typeFamily)} ×</button>}<p>{results.length.toLocaleString()} 个匹配</p>
      </div>
      <div className="kg-result-list">{results.slice(currentPage * 30, currentPage * 30 + 30).map((node) => <button key={node.id} className={node.id === anchor ? 'is-active' : ''} onClick={() => { if (mode === 'global') { select(node.id); } else focus(node.id); }}>
        <i style={{ background: clusterColors.nodeColor(node.id) }} /><span><strong>{node.title}</strong><small>{label(node.type)} · {index.adjacency.get(node.id)?.length ?? 0} 条关联</small><small title={(paths.get(node.id) ?? []).join('\n')}>{paths.get(node.id)?.[0]?.split('/').pop() ?? node.document_id?.slice(0, 12) ?? '当前知识库'}</small></span><ChevronRight size={14} />
      </button>)}{!results.length && <p className="kg-muted">没有匹配实体，请调整搜索或筛选。</p>}</div>
      <div className="kg-list-pagination"><Button variant="ghost" size="icon" aria-label="上一页实体" disabled={!currentPage} onClick={() => setPage(currentPage - 1)}><ChevronLeft /></Button><span>{currentPage + 1} / {resultPages}</span><Button variant="ghost" size="icon" aria-label="下一页实体" disabled={currentPage + 1 >= resultPages} onClick={() => setPage(currentPage + 1)}><ChevronRight /></Button></div>
    </aside>
    <div className="kg-main-panel">
      {graph.metadata?.warnings?.length ? <div role="status" className="kg-publication-note"><strong>图谱已发布，覆盖仍待补齐</strong>{graph.metadata.warnings.map((warning) => <p key={warning}>{warning}</p>)}</div> : null}
      <div className="kg-toolbar"><div className="kg-mode"><Button variant={mode === 'global' ? 'secondary' : 'ghost'} size="sm" onClick={() => setMode('global')}><Network />全局大图</Button><Button variant={mode === 'network' ? 'secondary' : 'ghost'} size="sm" onClick={() => setMode('network')}><GitBranch />关联网络</Button><Button variant={mode === 'overview' ? 'secondary' : 'ghost'} size="sm" onClick={() => setMode('overview')}><Boxes />关系分组</Button></div>
        {mode === 'network' && <div className="kg-toolbar-options"><NativeSelect aria-label="关系展开范围" value={depth} onChange={(e) => setDepth(Number(e.target.value))}><NativeSelectOption value={1}>1 层关联</NativeSelectOption><NativeSelectOption value={2}>2 层关联</NativeSelectOption><NativeSelectOption value={99}>完整连通子图</NativeSelectOption></NativeSelect><Button variant="ghost" size="sm" aria-pressed={labels} onClick={() => setLabels(!labels)}>关系名称{labels ? '开' : '关'}</Button><Button variant="ghost" size="sm" onClick={() => setLayoutVersion((v) => v + 1)}>重排</Button></div>}
      </div>
      {mode === 'global' ? <GlobalKnowledgeNetwork graph={graph} selected={selected} clusterColors={clusterColors} onSelect={(ids) => { if (ids.length) select(ids[0]); else { setSelected(''); setEdgeSelected(''); } setAggregateMembers(ids); }} onFocus={focus} onClass={(type) => { setType(''); setTypeFamily(type); setQuery(''); setPage(0); }} onEdge={setEdgeSelected} /> : mode === 'network' ? <>
        <div className="kg-network-heading"><Button variant="ghost" size="icon" aria-label="返回上个中心实体" disabled={!history.length} onClick={() => { const previous = history[history.length - 1]; setHistory(history.slice(0, -1)); setAnchor(previous); setSelected(previous); setEdgeSelected(''); }}><ArrowLeft /></Button><div><strong title={index.nodes.get(anchor)?.title}>{index.nodes.get(anchor)?.title ?? '选择实体开始探索'}</strong><span>当前 {view.graph.nodes.length} 个实体 · {view.graph.edges.length} 条关系{view.truncated ? ' · 已达 120 节点显示上限，请逐层探索' : ''}</span></div>
          <NativeSelect aria-label="筛选关系类型" value={predicate} onChange={(e) => { setPredicate(e.target.value); setEdgeSelected(''); }}><NativeSelectOption value="">全部关系</NativeSelectOption>{predicates.map((p) => <NativeSelectOption value={p} key={p}>{relations.get(p) ?? p}</NativeSelectOption>)}</NativeSelect>
        </div>
        <div className="kg-canvas-area"><GraphViewport vector label="实体关联图谱" resetKey={`${anchor}:${depth}:${predicate}:${layoutVersion}`}><NetworkCanvas key={`${anchor}:${depth}:${predicate}:${layoutVersion}`} graph={view.graph} anchor={anchor} selected={selected} edgeSelected={edgeSelected} onSelect={select} onFocus={focus} onEdge={setEdgeSelected} label={label} color={color} nodeColor={clusterColors.nodeColor} labels={labels} /></GraphViewport>
          {!anchor && <div className="kg-empty"><Network /><p>{loading ? '正在加载图谱…' : '请在左侧选择一个实体'}</p></div>}
        </div>
        <div className="kg-canvas-footer"><span>单击看详情 · 双击展开关联 · 拖动节点调整位置</span><span>全库 {graph.nodes.length.toLocaleString()} 实体 / {graph.edges.length.toLocaleString()} 关系</span></div>
      </> : <div className="kg-overview"><div className="kg-overview-intro"><h2>全局关联分布</h2><p>全库包含 {index.components.length.toLocaleString()} 个连通子图。</p><span>当前筛选匹配 {groups.length.toLocaleString()} 组 · 点击进入关联网络</span></div><div className="kg-component-grid">{groups.slice(groupPage * 12, groupPage * 12 + 12).map((c) => <button key={c.id} onClick={() => { focus(c.representative.id); setDepth(99); }}><span className="kg-component-icon"><Network /></span><strong>{c.representative.title}</strong><span>{c.nodes.length} 个实体 · {c.edges.length} 条关系</span><p>{c.nodes.slice(1, 4).map((n) => n.title).join(' · ')}</p><small>{paths.get(c.representative.id)?.[0]?.split('/').pop() ?? '当前知识库'}</small><ArrowRight size={16} /></button>)}</div><div className="kg-list-pagination"><Button variant="outline" size="sm" disabled={!groupPage} onClick={() => setOverviewPage(groupPage - 1)}>上一页</Button><span>{groupPage + 1} / {groupPages}</span><Button variant="outline" size="sm" disabled={groupPage + 1 >= groupPages} onClick={() => setOverviewPage(groupPage + 1)}>下一页</Button></div></div>}
    </div>
    <aside className="kg-inspector"><div className="kg-panel-heading"><FileText size={17} /><strong>{selectedEdge ? '关系与证据' : '实体详情'}</strong>{selectedEdge && <Button variant="ghost" size="icon" aria-label="返回实体详情" onClick={() => setEdgeSelected('')}><X /></Button>}</div>
      <div className="kg-inspector-body">{selectedEdge ? <>
        <h2>{relationLabel(selectedEdge)}</h2><code>{selectedEdge.predicate ?? selectedEdge.description}</code>
        <div className="kg-triple"><button onClick={() => focus(selectedEdge.source)}>{index.nodes.get(selectedEdge.source)?.title}</button><ArrowDownIcon /><span>{relationLabel(selectedEdge)}</span><ArrowDownIcon /><button onClick={() => focus(selectedEdge.target)}>{index.nodes.get(selectedEdge.target)?.title}</button></div>
        <dl><dt>来源文本块</dt><dd>{selectedEdge.text_unit_ids.length}</dd></dl>
        <h3>原文证据 <span>{selectedEdge.evidence?.length ?? 0}</span></h3>
        {selectedEdge.evidence?.map((v, i) => <article className="kg-evidence" key={i}><blockquote>{v.evidence_text}</blockquote><strong>{v.source_path.split('/').pop()}</strong><p>{v.source_locator}</p>{v.text_unit_id && <a href={serviceUrl(v.url ?? `/api/sources/${encodeURIComponent(v.text_unit_id)}?index_version=${graph.revision}`)} target="_blank" rel="noreferrer">查看完整文本块</a>}<details><summary>来源详情</summary><p>{v.source_path}</p><code>{v.document_id}</code></details></article>)}
        {!selectedEdge.evidence?.length && <p className="kg-muted">此关系未提供独立原文片段。{selectedEdge.description}</p>}
      </> : selectedNode ? <>
        <span className="kg-type-tag" style={{ color: color(selectedNode.type) }}>{label(selectedNode.type)}</span><h2>{selectedNode.title}</h2>{selectedNode.original_title && selectedNode.original_title !== selectedNode.title && <p className="kg-muted">原名：{selectedNode.original_title}</p>}
        {aggregateMembers.length > 1 && <details className="kg-aggregate-members" open><summary>同名实体 · {aggregateMembers.length}</summary>{aggregateMembers.map((id) => { const n = index.nodes.get(id)!; return <button key={id} onClick={() => { setSelected(id); setEdgeSelected(''); onSelectNode(n); }} className={selected === id ? 'is-active' : ''}><strong>{n.title}</strong><small>{scopeLabels[n.scope ?? ''] ?? n.scope} · {paths.get(id)?.[0]?.split('/').pop() ?? n.document_id?.slice(0, 12)}</small><code>{id.slice(0, 10)}</code></button>; })}</details>}
        <div className="kg-inspector-actions"><Button variant="outline" size="sm" onClick={() => focus(selectedNode.id)}><Focus />以此为中心</Button></div>
        <dl><dt>证据来源</dt><dd>{(paths.get(selectedNode.id) ?? []).map((p) => <span key={p} title={p}>{p.split('/').pop()}<br /></span>)}</dd></dl>
        <details className="kg-identity"><summary>描述与实体编号</summary>{selectedNode.aliases && <p>原文名称：{selectedNode.aliases.join("、")}</p>}{selectedNode.identity_context && <p>身份条件：{selectedNode.identity_context}</p>}<p>{selectedNode.description}</p><code>{selectedNode.id}</code></details>
        {!selectedEdges.length && selectedNode.evidence?.map((v, i) => <article className="kg-evidence" key={i}><blockquote>{v.evidence_text}</blockquote><strong>{v.source_path.split('/').pop()}</strong><p>{v.source_locator}</p>{v.text_unit_id && <a href={serviceUrl(v.url ?? `/api/sources/${encodeURIComponent(v.text_unit_id)}?index_version=${graph.revision}`)} target="_blank" rel="noreferrer">查看完整文本块</a>}</article>)}
        <h3>全部直接关联 <span>{selectedEdges.length}</span></h3><p className="kg-muted">包含画布筛选外的关系，点击查看证据。</p>
        <div className="kg-relation-list">{selectedEdges.map((e) => <button key={e.id} onClick={() => setEdgeSelected(e.id)}><span>{e.source === selected ? '出' : '入'} <ArrowRight size={13} /> {relationLabel(e)}</span><strong>{index.nodes.get(e.source === selected ? e.target : e.source)?.title}</strong><small>{e.evidence?.length ?? 0} 段证据</small></button>)}</div>
      </> : <p className="kg-muted">选择实体或关系，查看类型、方向和来源证据。</p>}</div>
    </aside>
  </section>;
}
function ArrowDownIcon() { return <ArrowRight size={16} style={{ transform: 'rotate(90deg)' }} />; }
