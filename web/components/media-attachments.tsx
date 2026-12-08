'use client';
import {useState} from 'react';
import {Button} from '@/components/ui/button';
import {ragRequest} from '@/lib/enterprise-rag';
import {serviceUrl} from '@/lib/service';
export type Attachment = {asset_id:string; width:number; height:number; selected?:boolean};
export function MediaAttachments({items,onChange,ensureConversation,disabled,kbId,onBusy}:{items:Attachment[];onChange:(items:Attachment[])=>void;ensureConversation:()=>Promise<string>;disabled:boolean;kbId:string;onBusy:(busy:boolean)=>void}) {
  const [uploading,setUploading]=useState(false), [error,setError]=useState(''), [notice,setNotice]=useState('');
  async function upload(files:FileList|null) {
    if (!files?.length) return;
    const selected=Array.from(files); // Snapshot before input reset and the first await.
    setUploading(true);onBusy(true);setError('');setNotice('');
    const uploaded=[...items];
    try {
      if (uploaded.length+selected.length>8) throw new Error('每次最多选择 8 张图片');
      const id=await ensureConversation();
      for (const file of selected) {
        const body=new FormData();body.append('file',file);
        const asset=await ragRequest<Attachment>(`/conversations/${id}/attachments`,{method:'POST',body});
        uploaded.push({...asset,selected:true});onChange([...uploaded]);
      }
    } catch(error) {setError(error instanceof Error ? error.message : '图片上传失败');}
    finally {setUploading(false);onBusy(false);}
  }
  return <div className="media-attachments"><label className="rag-upload">{uploading ? '上传中…' : '添加图片'}<input aria-label="添加会话图片" type="file" accept="image/png,image/jpeg,image/webp" multiple disabled={disabled || uploading} onChange={e=>{void upload(e.target.files);e.target.value='';}}/></label>
    <small>勾选的图片用于本次提问；仅保存在当前会话。</small>
    {error && <p role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
    <div className="attachment-grid">{items.map((item,index)=><figure key={item.asset_id}>
      <a href={serviceUrl(`/api/media/${item.asset_id}`)} target="_blank" rel="noreferrer"><img src={serviceUrl(`/api/media/${item.asset_id}/preview`)} alt={`会话图片 ${index+1}`} /></a>
      <label><input type="checkbox" checked={item.selected ?? false} disabled={disabled || uploading} onChange={e=>onChange(items.map(a=>a.asset_id===item.asset_id ? {...a,selected:e.target.checked}:a))}/>本次使用</label>
      <small>{item.width} × {item.height}</small>
      <Button type="button" variant="outline" disabled={disabled || uploading || !kbId} onClick={()=>{void ensureConversation().then(id=>ragRequest(`/conversations/${id}/attachments/${item.asset_id}/import`,{method:'POST',body:JSON.stringify({kb_id:kbId})})).then(()=>setNotice('已复制到知识库，等待解析与建库。')).catch(e=>setError(String(e)));}}>加入知识库</Button>
    </figure>)}</div>
  </div>;
}
