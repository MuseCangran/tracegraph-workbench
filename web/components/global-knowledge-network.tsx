'use client';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Expand, Focus, Minus, Plus, Shrink } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { fitGraphCamera, resizeGraphCamera, type ViewportSize } from '@/lib/graph-camera';
import { categoryOpacity, nodeScreenRadius } from '@/lib/graph-zoom-display';
import { circleNodeLabel } from '@/lib/graph-node-label';
import { entityOverviewGraph, type OverviewNode } from '@/lib/graph-overview';
import type { graphClusterColors } from '@/lib/graph-cluster-colors';
import type { GraphPayload } from '@/lib/rag-types';


const predicates = new Map<string, string>();
export function GlobalKnowledgeNetwork({graph,selected,clusterColors,onSelect,onFocus,onClass,onEdge}: {
  graph:GraphPayload;selected:string;clusterColors:ReturnType<typeof graphClusterColors>;
  onSelect:(ids:string[])=>void;onFocus:(id:string)=>void;onClass:(type:string)=>void;onEdge:(id:string)=>void;
}) {
  const [aggregate,setAggregate]=useState(true),[expanded,setExpanded]=useState(false);
  const nodeColor=(node:OverviewNode)=>clusterColors.typeColor(node.type);
  const network=useMemo(()=>entityOverviewGraph(graph,[],aggregate),[graph,aggregate]);
  const container=useRef<HTMLDivElement>(null),canvas=useRef<HTMLCanvasElement>(null);
  const [size,setSize]=useState({w:0,h:0}),[camera,setCamera]=useState({x:400,y:300,scale:.15});
  const previousViewport=useRef<ViewportSize | null>(null);
  const [hovered,setHovered]=useState('');
  const drag=useRef<{x:number;y:number;originX:number;originY:number;moved:boolean}|null>(null);
  const focusId=network.memberToGroup.get(selected)??'';
  useEffect(()=>{
    const root=container.current;if(!root)return;
    const observer=new ResizeObserver(([entry])=>{
      const w=entry.contentRect.width,h=entry.contentRect.height;
      if(w>0&&h>0)setSize(previous=>previous.w===w&&previous.h===h?previous:{w,h});
    });
    observer.observe(root);return()=>observer.disconnect();
  },[]);
  const bounds=useMemo(()=>{
    const points=[...network.nodes,...network.categoryNodes];
    const minX=Math.min(-200,...points.map(n=>n.x-120)),maxX=Math.max(200,...points.map(n=>n.x+120));
    const minY=Math.min(-200,...points.map(n=>n.y-120)),maxY=Math.max(200,...points.map(n=>n.y+120));
    return {x:(minX+maxX)/2,y:(minY+maxY)/2,w:maxX-minX,h:maxY-minY};
  },[network]);
  const fitScale=fitGraphCamera(bounds,size).scale;
  const categoriesAlpha=categoryOpacity(camera.scale,fitScale);
  const categories=useMemo(()=>{
    const visible: OverviewNode[]=[];
    if(categoriesAlpha<=0)return visible;
    // Keep the largest categories readable at overview scale without covering each other.
    for(const node of network.categoryNodes){
      const radius=nodeScreenRadius(node,camera.scale);
      if(visible.every(other=>Math.hypot(node.x-other.x,node.y-other.y)*camera.scale>radius+nodeScreenRadius(other,camera.scale)+8))visible.push(node);
    }
    return visible;
  },[network,camera.scale,categoriesAlpha]);
  const drawnNodes=useMemo(()=>[...network.nodes,...categories],[network,categories]);
  const drawnById=useMemo(()=>new Map(drawnNodes.map(node=>[node.id,node])),[drawnNodes]);
  const activeId=hovered&&drawnById.has(hovered)?hovered:focusId;
  const active=drawnById.get(activeId);
  const connected=useMemo(()=>{
    const result=new Set([activeId]);
    network.links.forEach(e=>{if(e.source===activeId)result.add(e.target);if(e.target===activeId)result.add(e.source);});
    if(active?.hub)active.members.forEach(member=>{const group=network.memberToGroup.get(member.id);if(group)result.add(group);});
    return result;
  },[activeId,active,network]);

  function fit(){setCamera(fitGraphCamera(bounds,size));}
  useEffect(()=>{
    if(size.w<=0||size.h<=0)return;
    const frame=requestAnimationFrame(()=>{
      const previous=previousViewport.current;
      previousViewport.current=size;
      setCamera(camera=>resizeGraphCamera(camera,previous,size,bounds));
    });
    return()=>cancelAnimationFrame(frame);
  },[bounds,size]);
  function zoom(factor:number,x=size.w/2,y=size.h/2){setCamera(c=>{const scale=Math.max(.025,Math.min(5,c.scale*factor));return{x:x-(x-c.x)*scale/c.scale,y:y-(y-c.y)*scale/c.scale,scale};});}
  // Keep a searched or selected entity visible, even when it belongs to a small cluster.
  const previousSelected=useRef(selected);
  useEffect(()=>{const node=network.nodeById.get(focusId);if(!node||!selected||previousSelected.current===selected)return;previousSelected.current=selected;const frame=requestAnimationFrame(()=>setCamera(c=>({...c,x:size.w/2-node.x*c.scale,y:size.h/2-node.y*c.scale})));return()=>cancelAnimationFrame(frame);},[focusId,network,selected,size]);
  useEffect(()=>{
    const el=canvas.current;if(!el)return;
    function wheel(e:WheelEvent){e.preventDefault();const rect=el!.getBoundingClientRect();zoom(Math.exp(-e.deltaY*.0015),e.clientX-rect.left,e.clientY-rect.top);}
    el.addEventListener('wheel',wheel,{passive:false});return()=>el.removeEventListener('wheel',wheel);
  },[size]); // zoom reads camera through its state updater.
  useEffect(()=>{
    if(!expanded)return;
    const key=(e:KeyboardEvent)=>{if(e.key==='Escape')setExpanded(false);};
    window.addEventListener('keydown',key);return()=>window.removeEventListener('keydown',key);
  },[expanded]);
  useEffect(()=>{
    const el=canvas.current,ctx=el?.getContext('2d');if(!el||!ctx)return;
    const dpr=window.devicePixelRatio||1;el.width=size.w*dpr;el.height=size.h*dpr;
    ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,size.w,size.h);
    const screenRadius=(n:OverviewNode)=>nodeScreenRadius(n,camera.scale);
    const point=(n:OverviewNode)=>({x:n.x*camera.scale+camera.x,y:n.y*camera.scale+camera.y});
    for(const edge of network.links){
      const a=network.nodeById.get(edge.source)!,b=network.nodeById.get(edge.target)!,p=point(a),q=point(b);
      const incident=edge.source===activeId||edge.target===activeId;
      ctx.strokeStyle=incident?'#1476b6e0':activeId?'#6d93b53d':'#4987b46b';
      ctx.lineWidth=incident?1.5:.8;
      ctx.beginPath();
      if(a.id===b.id)ctx.arc(p.x+8,p.y-8,Math.max(7,14*camera.scale),.3,Math.PI*1.9);
      else {ctx.moveTo(p.x,p.y);ctx.lineTo(q.x,q.y);}ctx.stroke();
      if(edge.kind==='relation'&&a.id!==b.id&&(incident||camera.scale>.55)){
        const angle=Math.atan2(q.y-p.y,q.x-p.x),r=screenRadius(b)+2;
        const x=q.x-Math.cos(angle)*r,y=q.y-Math.sin(angle)*r;
        ctx.fillStyle=ctx.strokeStyle;ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(x-6*Math.cos(angle-.45),y-6*Math.sin(angle-.45));ctx.lineTo(x-6*Math.cos(angle+.45),y-6*Math.sin(angle+.45));ctx.closePath();ctx.fill();
        if(incident&&camera.scale>.3){ctx.font='12px sans-serif';ctx.textAlign='center';ctx.fillStyle='#296482';ctx.fillText(predicates.get(edge.predicate)??edge.predicate,(p.x+q.x)/2,(p.y+q.y)/2-5);}
      }
    }
    ctx.setLineDash([]);
    // Category navigation is visible in overview; entity names appear as the whole view is enlarged.
    for(const node of drawnNodes){
      const p=point(node),r=screenRadius(node);
      if(p.x< -r||p.x>size.w+r||p.y< -r||p.y>size.h+r)continue;
      ctx.globalAlpha=(node.hub?categoriesAlpha:1)*(activeId&&!connected.has(node.id)?.6:1);
      ctx.beginPath();ctx.arc(p.x,p.y,r,0,Math.PI*2);ctx.fillStyle=nodeColor(node);ctx.fill();
      if(node.id===activeId){ctx.strokeStyle='#123f64';ctx.lineWidth=2.5;ctx.stroke();}
      if(r>=14){
        const text=circleNodeLabel(node.title,r,16,(value,font)=>{ctx.font=`600 ${font}px sans-serif`;return ctx.measureText(value).width;});
        ctx.save();ctx.beginPath();ctx.arc(p.x,p.y,r-2,0,Math.PI*2);ctx.clip();
        ctx.font=`600 ${text.fontSize}px sans-serif`;ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillStyle='#fff';
        text.lines.forEach((line,i)=>ctx.fillText(line,p.x,p.y+text.startY+i*text.lineHeight));
        ctx.restore();
      }
    }
    ctx.globalAlpha=1;
  },[network,size,camera,activeId,connected,clusterColors,drawnNodes,categoriesAlpha]);
  function hit(x:number,y:number){
    let closest:OverviewNode|undefined,distance=Infinity;
    for(const n of drawnNodes){if(n.hub&&categoriesAlpha<.25)continue;const d=Math.hypot(n.x*camera.scale+camera.x-x,n.y*camera.scale+camera.y-y);if(d<Math.max(7,nodeScreenRadius(n,camera.scale)+3)&&d<distance){closest=n;distance=d;}}
    return closest;
  }
  function xy(event:React.PointerEvent|React.MouseEvent){const rect=canvas.current!.getBoundingClientRect();return{x:event.clientX-rect.left,y:event.clientY-rect.top};}
  const activeEdges=active?network.links.filter(e=>e.kind==='relation'&&(e.source===active.id||e.target===active.id)):[];
  return <div className={`kg-global ${expanded?'is-expanded':''}`}>
    <div className="kg-global-options">{(graph.metadata?.pipeline_version ?? 0) < 2 && <label><input type="checkbox" checked={aggregate} onChange={e=>setAggregate(e.target.checked)}/>同名同类聚合</label>}<span>{network.conceptCount.toLocaleString()} 个节点 · {network.links.length.toLocaleString()} 组关系</span></div>
    <div className="kg-global-canvas" ref={container}>
      <canvas ref={canvas} style={{width:'100%',height:'100%',cursor:hovered?'pointer':'grab'}} aria-label={`全局知识图谱：${graph.nodes.length}个原始实体，${graph.edges.length}条原始关系。使用左侧列表可通过键盘选择实体。`}
        onPointerDown={e=>{if(e.button!==0)return;const p=xy(e);drag.current={...p,originX:camera.x,originY:camera.y,moved:false};e.currentTarget.setPointerCapture(e.pointerId);}}
        onPointerMove={e=>{const p=xy(e),d=drag.current;if(d){const dx=p.x-d.x,dy=p.y-d.y;if(Math.hypot(dx,dy)>4)d.moved=true;if(d.moved)setCamera(c=>({...c,x:d.originX+dx,y:d.originY+dy}));}else setHovered(hit(p.x,p.y)?.id??'');}}
        onPointerUp={e=>{if(e.currentTarget.hasPointerCapture(e.pointerId))e.currentTarget.releasePointerCapture(e.pointerId);}}
        onPointerCancel={()=>{drag.current=null;}} onPointerLeave={()=>setHovered('')}
        onClick={e=>{const moved=drag.current?.moved;drag.current=null;if(moved)return;const p=xy(e),n=hit(p.x,p.y);if(n){if(n.hub)onClass(n.type);else onSelect(n.members.map(m=>m.id));}else onSelect([]);}}
        onDoubleClick={e=>{const p=xy(e),n=hit(p.x,p.y);if(n&&!n.hub)onFocus(n.members[0].id);}}/>
      <div className="kg-global-legend"><span><i/>业务关系</span><small>放大查看圈内名称 · 拖动平移 · 双击进入局部</small></div>
      {active&&<div className="kg-global-hover"><strong>{active.title}</strong><span>{active.hub?`实体类别 · ${active.members.length} 个来源实体`:`${active.members.length} 个来源实体 · ${activeEdges.reduce((sum,e)=>sum+e.edgeIds.length,0)} 条关联`}</span></div>}
      <div className="kg-global-controls"><Button variant="ghost" size="icon" aria-label="缩小全局图谱" onClick={()=>zoom(1/1.3)}><Minus/></Button><span>{Math.round(camera.scale/fitScale*100)}%</span><Button variant="ghost" size="icon" aria-label="放大全局图谱" onClick={()=>zoom(1.3)}><Plus/></Button><Button variant="ghost" size="icon" aria-label="适应全图" onClick={fit}><Focus/></Button><Button variant="ghost" size="icon" aria-label={expanded?'退出全屏':'全屏全局图谱'} onClick={()=>setExpanded(!expanded)}>{expanded?<Shrink/>:<Expand/>}</Button></div>
    </div>
    <div className="kg-global-edge-strip"><span>当前节点关系</span>{activeEdges.length ? activeEdges.slice(0,8).map((e,i)=><button key={i} onClick={()=>onEdge(e.edgeIds[0])}>{predicates.get(e.predicate)??e.predicate} · {e.edgeIds.length}</button>) : <span>悬停或选中节点查看关系</span>}</div>
    <div className="kg-canvas-footer"><span>单击看详情 · 双击展开关联</span><span>全库 {graph.nodes.length.toLocaleString()} 实体 / {graph.edges.length.toLocaleString()} 关系</span></div>
  </div>;
}
