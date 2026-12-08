'use client';
import {useEffect,useState} from 'react';
import {Button} from '@/components/ui/button';
import {KnowledgeGraphExplorer} from '@/components/knowledge-graph-explorer';
import {graphClusterColors} from '@/lib/graph-cluster-colors';
import {knowledgeRequest, type KnowledgeBase} from '@/lib/knowledge-api';
import type {GraphPayload} from '@/lib/rag-types';
export function EnterpriseGraph(){
 const [kbs,setKbs]=useState<KnowledgeBase[]>([]),[kb,setKb]=useState(''),[filter,setFilter]=useState(''),[graph,setGraph]=useState<GraphPayload|null>(null),[error,setError]=useState(''),[offset,setOffset]=useState(0);
 useEffect(()=>{knowledgeRequest<KnowledgeBase[]>('/knowledge-bases').then(rows=>{setKbs(rows);setKb(rows[0]?.id??'');}).catch(e=>setError(e.message));},[]);
 async function load(next=offset){if(!kb)return;setError('');try{setGraph(await knowledgeRequest<GraphPayload>(`/rag/graph?kb_id=${kb}&filter=${encodeURIComponent(filter)}&offset=${next}`));setOffset(next);}catch(e){setGraph(null);setError(e instanceof Error?e.message:'图服务不可用');}}
 useEffect(()=>{setGraph(null);setOffset(0);},[kb]);
 const colors=graph?graphClusterColors(graph):null;
 return <section className="rag-surface"><div className="wb-surface-heading"><div><h1>知识图谱与原文</h1><p>实体与关系仅来自选定知识库的完整发布版本；关系中的模型描述需核对原文。</p></div></div><div className="rag-toolbar"><label>图谱知识库<select aria-label="图谱知识库" value={kb} onChange={e=>setKb(e.target.value)}>{kbs.map(b=><option key={b.id} value={b.id}>{b.name}</option>)}</select></label><label>实体名称<input aria-label="实体名称" value={filter} onChange={e=>setFilter(e.target.value)}/></label><Button onClick={()=>void load(0)} disabled={!kb}>读取图谱</Button></div>{error&&<p className="rag-error" role="alert">{error}</p>}{!graph&&!error&&<p>选择知识库并读取图谱。模型配置和完整版本发布尚未完成时，此处会保持不可用。</p>}{graph&&colors&&<><p>{graph.stats.entities} 个实体 / {graph.stats.relationships} 条关系 · 版本 {graph.revision?.slice(0,10)}</p>{graph.metadata?.warnings?.map(w=><p key={w}>{w}</p>)}<KnowledgeGraphExplorer key={`${graph.revision}:${offset}:${filter}`} graph={graph} classFilter={null} matchesClass={(a,b)=>a===b} label={x=>x} color={colors.typeColor} onSelectNode={()=>{}}/><div className="rag-toolbar"><Button disabled={offset===0} onClick={()=>void load(Math.max(0,offset-60))}>上一页</Button><Button disabled={graph.nodes.length<60} onClick={()=>void load(offset+60)}>下一页</Button></div></>}</section>;
}
