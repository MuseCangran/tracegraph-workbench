'use client';
import {useEffect,useMemo,useRef,useState} from 'react';
import {Button} from '@/components/ui/button';
import {KnowledgeApiError} from '@/lib/knowledge-api';
import {ragRequest,type RunGraph,type RunGraphEdge} from '@/lib/enterprise-rag';

export function RunKnowledgeGraph({runId,focus,onSource,onInvalidated}:{runId:string;focus:string;onSource:(id:string)=>void;onInvalidated:()=>void}) {
  const [view,setView]=useState<'cited'|'related'>('cited');
  const [graph,setGraph]=useState<RunGraph|null>(null);
  const [selected,setSelected]=useState('');
  const [error,setError]=useState('');
  const [loading,setLoading]=useState(false);
  const [zoom,setZoom]=useState(1);
  const requests=useRef(0),canvas=useRef<HTMLDivElement|null>(null);
  function fit(){setZoom(Math.max(.3,Math.min(1,(canvas.current?.clientWidth??720)/720)));canvas.current?.scrollTo({top:0,left:0});}
  useEffect(()=>{
    requests.current++;const controller=new AbortController();setGraph(null);setSelected('');setLoading(true);setError('');
    ragRequest<RunGraph>(`/runs/${encodeURIComponent(runId)}/knowledge-graph?view=${view}`,{signal:controller.signal})
      .then(value=>{if(!controller.signal.aborted)setGraph(value);})
      .catch(issue=>{if(controller.signal.aborted)return;if(issue instanceof KnowledgeApiError && [401,403,410].includes(issue.status))onInvalidated();else setError('暂时无法读取本轮图谱，请重新打开。');})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return ()=>{requests.current++;controller.abort();};
  },[runId,view]);
  const positions=useMemo(()=>new Map((graph?.nodes??[]).map((node,i)=>[node.id,{x:125+(i%3)*220,y:65+Math.floor(i/3)*120}])),[graph]);
  const focused=graph?.edges.find(e=>e.id===selected) ?? graph?.edges.find(e=>e.evidence_groups.some(group=>group.includes(focus)));
  function selectEdge(edge:RunGraphEdge) {setSelected(edge.id);const id=edge.evidence_groups[0]?.[0];if(id)onSource(id);}
  async function more() {
    if(!graph?.truncation.next_cursor || loading)return;
    setLoading(true);setError('');const token=requests.current;
    try {const next=await ragRequest<RunGraph>(`/runs/${encodeURIComponent(runId)}/knowledge-graph?view=${view}&cursor=${encodeURIComponent(graph.truncation.next_cursor)}`);if(token!==requests.current)return;setGraph(next);setSelected('');}
    catch(issue){if(token!==requests.current)return;if(issue instanceof KnowledgeApiError && [401,403,410].includes(issue.status))onInvalidated();else setError('图谱范围已变化，请重新打开。');}
    finally{if(token===requests.current)setLoading(false);}
  }
  return <section className="answer-graph" aria-label="本次回答相关图谱">
    <header><div><h2>相关图谱</h2><p>只显示本次回答检索到的知识关系</p></div><div className="graph-view-switch" aria-label="图谱范围">{(['cited','related'] as const).map(value=><button key={value} aria-pressed={view===value} onClick={()=>setView(value)}>{value==='cited'?'本次引用':'关联线索'}</button>)}</div></header>
    {error && <p role="alert">{error}</p>}
    {loading && <p role="status">正在读取图谱…</p>}
    {graph?.status==='building' && <p role="status">正在整理，尚非最终引用。</p>}
    {graph && !graph.edges.length && <div className="run-graph-empty"><h3>{graph.status==='unavailable'?'这次回答未保存可恢复的图谱记录':view==='cited'&&graph.status==='ready'?'本次引用中没有知识关系':'这次回答没有可展示的知识关系'}</h3><p>{view==='cited'?'可以切换“关联线索”查看此次检索记录，也可以继续核对原文。':'来源仍可从回答下方打开。'}</p></div>}
    {!!graph?.edges.length && <>
      <div className="graph-canvas-actions"><Button variant="outline" onClick={()=>setZoom(z=>Math.max(.6,z-.2))} aria-label="缩小图谱">−</Button><Button variant="outline" onClick={fit}>适应画布</Button><Button variant="outline" onClick={()=>setZoom(z=>Math.min(2,z+.2))} aria-label="放大图谱">＋</Button><Button variant="outline" disabled={!focused} onClick={()=>{if(!focused)return;const p=positions.get(focused.source);if(p)canvas.current?.scrollTo({left:Math.max(0,p.x*zoom-150),top:Math.max(0,p.y*zoom-100),behavior:'smooth'});}}>聚焦当前关系</Button><span>{graph.nodes.length} 个节点 · {graph.edges.length} 条关系</span></div>
      <div ref={canvas} className="run-graph-canvas" tabIndex={0} aria-label="图谱画布，可滚动；下方提供同源关系列表">
        <svg width={720*zoom} height={Math.max(300,Math.ceil(graph.nodes.length/3)*120)*zoom} viewBox={`0 0 720 ${Math.max(300,Math.ceil(graph.nodes.length/3)*120)}`} role="img" aria-label="本轮知识关系图">
          {graph.edges.map(edge=>{const a=positions.get(edge.source),b=positions.get(edge.target);if(!a||!b)return null;return <g key={edge.id} role="button" tabIndex={0} aria-label={`选择关系：${edge.relation_label}`} onClick={()=>selectEdge(edge)} onKeyDown={event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();selectEdge(edge);}}} className={focused?.id===edge.id?'is-selected':''}><line x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={focused?.id===edge.id?'#3563d9':'#b1bdcf'} strokeWidth={focused?.id===edge.id?3:1.5} strokeDasharray={edge.evidence_status==='cited'?undefined:'6 4'}/><text x={(a.x+b.x)/2} y={(a.y+b.y)/2-8} textAnchor="middle" className="graph-edge-label">{edge.relation_label}</text></g>;})}
          {graph.nodes.map(node=>{const p=positions.get(node.id)!;return <g key={node.id} role="button" tabIndex={0} aria-label={`查看 ${node.label} 的关系`} onClick={()=>{const edge=graph.edges.find(e=>e.source===node.id||e.target===node.id);if(edge)selectEdge(edge);}} onKeyDown={event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();const edge=graph.edges.find(e=>e.source===node.id||e.target===node.id);if(edge)selectEdge(edge);}}} transform={`translate(${p.x},${p.y})`}><rect x={-88} y={-23} width={176} height={46} rx={node.kind==='entity'?23:7} fill="#fff" stroke={focused&&(focused.source===node.id||focused.target===node.id)?'#3563d9':'#d6deeb'} strokeWidth="2"/><title>{node.label}</title><text textAnchor="middle" dy="5" fill="#202633">{node.label.length>14?node.label.slice(0,13)+'…':node.label}</text></g>;})}
        </svg>
      </div>
      <p className="graph-legend">实线：本次引用关联 · 虚线：检索线索；关系不代表事实已核验。</p>
      <div className="graph-relations"><h3>关系列表</h3>{graph.edges.map(edge=><button key={edge.id} aria-pressed={focused?.id===edge.id} onClick={()=>selectEdge(edge)}><span>{graph.nodes.find(n=>n.id===edge.source)?.label}</span><strong>{edge.relation_label}</strong><span>{graph.nodes.find(n=>n.id===edge.target)?.label}</span><small>{edge.origin} · {edge.evidence_status==='cited'?'本次引用':'未用于最终引用'}</small></button>)}</div>
      {focused && <section className="graph-relation-detail"><h3>关系与完整证据组</h3><p>{focused.association_only?'关联关系':'资料中记录的关系'} · {focused.polarity==='negative'?'否定表述':'肯定表述'}{focused.business_version&&` · ${focused.business_version}`}{focused.unit&&` · 单位 ${focused.unit}`}</p>{focused.description&&<p>原关系描述：{focused.description}</p>}{focused.applicability!=='applicable'&&<p>适用条件：{focused.applicability==='incompatible'?'不适用':focused.applicability==='conflicting'?'存在冲突':'尚未确认'}</p>}{Object.entries(focused.conditions).map(([k,v])=><p key={k}>条件：{k} · {v}</p>)}{focused.exceptions.map((v,i)=><p key={i}>例外：{v}</p>)}{focused.evidence_groups.map((group,index)=><div key={index}>{group.map((id,i)=><button key={id} aria-pressed={focus===id} onClick={()=>onSource(id)}>{i+1} / {group.length} · {graph.sources.find(s=>s.evidence_id===id)?.document_name??`来源 ${i+1}`}</button>)}</div>)}</section>}
      {graph.truncation.reason && <p role="status">已展示部分关系。{graph.truncation.has_more?<Button variant="outline" disabled={loading} onClick={()=>void more()}>下一组关系</Button>:'已达到本轮展示上限，请按引用核对来源。'}</p>}
    </>}
  </section>;
}
