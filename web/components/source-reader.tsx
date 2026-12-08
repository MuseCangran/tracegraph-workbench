'use client';
import {useEffect,useRef,useState} from 'react';
import {Button} from '@/components/ui/button';
import type {Evidence} from '@/lib/enterprise-rag';
import {locatorLabel,sourceViewport} from '@/lib/media-locators';
import {serviceUrl} from '@/lib/service';
export function SourceReader({source,error,onClose}:{source:Evidence|null;error:string;onClose:()=>void}) {
  const [zoom,setZoom]=useState(1), [size,setSize]=useState({width:1,height:1}), [imageFailed,setImageFailed]=useState(false);
  const frame=useRef<HTMLDivElement|null>(null);
  const [availableWidth,setAvailableWidth]=useState(320);
  useEffect(()=>{
    const node=frame.current;if(!node)return;
    const resize=()=>setAvailableWidth(node.clientWidth || 320);
    resize();const observer=new ResizeObserver(resize);observer.observe(node);
    return ()=>observer.disconnect();
  },[source?.evidence_id]);
  if (!source && !error) return null;
  const region=source?.observations?.find(o=>o.region)?.region;
  const viewport={width:Math.min(size.width,availableWidth)*zoom,height:Math.min(size.width,availableWidth)*size.height/size.width*zoom};
  let overlay;
  try {if(region) overlay=sourceViewport(region,size,viewport).region;} catch {overlay=undefined;}
  return <article className="rag-box rag-source" aria-label="来源阅读器"><div className="rag-toolbar"><h2>来源证据</h2><Button variant="outline" onClick={onClose}>收起来源</Button></div>
    {error && <p role="alert">来源不可访问：{error}</p>}
    {source && <><strong>{source.document_name}</strong><p>{source.locator ? locatorLabel(source.locator) : source.spans.map(s=>locatorLabel(s.locator)).join('；')}</p>
      {source.media_url && <><label>原图缩放 <input aria-label="原图缩放" type="range" min="1" max="3" step="0.25" value={zoom} onChange={e=>setZoom(Number(e.target.value))}/></label>
        {imageFailed ? <p role="alert">原图已失效或无权访问，请重新打开来源。</p> : <div className="source-image-scroll" ref={frame} tabIndex={0}><div style={{position:'relative',...viewport}}>
          <img src={serviceUrl(source.media_url)} alt={`${source.document_name} 原图`} style={{width:'100%',height:'100%'}} onLoad={e=>setSize({width:e.currentTarget.naturalWidth,height:e.currentTarget.naturalHeight})} onError={()=>setImageFailed(true)}/>
          {overlay && <span className="source-region" style={{position:'absolute',...overlay}} aria-label="本次读取区域"/>}
        </div></div>}</>}
      {(source.display_text || source.excerpt) && <pre>{source.display_text ?? source.excerpt}</pre>}
      {source.observations?.map(o=><section key={o.observation_id}><strong>派生观察 · {o.method} · 不确定性 {o.uncertainty}</strong><p>{o.text}</p></section>)}
      {source.table_result && <><p>运算：{source.table_result.operation} · 结果：{source.table_result.value ?? '原始单元格'} {source.table_result.unit ?? ''}</p><div className="rag-table-wrap"><table><caption>参与运算的来源单元格</caption><thead><tr><th>单元格</th><th>值</th><th>单位</th><th>类型</th></tr></thead><tbody>{source.table_result.cells.map(c=><tr className="source-cell" key={c.address}><th>{c.address}</th><td>{c.value ?? '未知'}</td><td>{c.unit ?? '未标注'}</td><td>{c.value_kind}</td></tr>)}</tbody></table></div></>}
      <small>{source.document_version_id ? `文档版本 ${source.document_version_id.slice(0,10)}` : '会话附件'} · {source.in_context ? '已进入回答上下文' : '未进入回答上下文'}</small>
      {source.original_url && <a href={serviceUrl(source.original_url)} target="_blank" rel="noreferrer">查看授权原件</a>}
    </>}
  </article>;
}
