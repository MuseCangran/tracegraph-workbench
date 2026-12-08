'use client';
import {useEffect,useRef,useState} from 'react';
import {RefreshCw} from 'lucide-react';
import {Button} from '@/components/ui/button';
import {ragRequest,type IndexState} from '@/lib/enterprise-rag';
import {KnowledgeApiError} from '@/lib/knowledge-api';
import type {ProductLocation} from '@/lib/product-navigation';
import {publicationState,publicationSubmissionMessage} from '@/lib/publication';

const statusNames:Record<string,string>={building:'正在准备',queued:'等待处理',ready:'已就绪',failed:'准备失败',cancelled:'已取消',superseded:'已被新版本替代',invalidated:'资料范围已失效',empty:'无图谱关系'};
export function KnowledgePublication({kbId,canWrite,onPublished,onNavigate}:{kbId:string;canWrite:boolean;onPublished?:()=>void;onNavigate?:(location:ProductLocation)=>void}) {
  const [indexes,setIndexes]=useState<IndexState|null>(null),[error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false);
  const mounted=useRef(true);
  useEffect(()=>{
    mounted.current=true;
    const controller=new AbortController();let pending=false;
    async function read(){if(pending)return;pending=true;try{const result=await ragRequest<IndexState>(`/knowledge-bases/${encodeURIComponent(kbId)}/indexes`,{signal:controller.signal});if(!controller.signal.aborted){setIndexes(result);setError('');}}catch(issue){if(!controller.signal.aborted){setError(issue instanceof Error?issue.message:'暂时无法读取问答资料状态');if(issue instanceof KnowledgeApiError&&[401,403,404,410].includes(issue.status))setIndexes(null);}}finally{pending=false;}}
    void read();const timer=setInterval(()=>void read(),5000);
    return()=>{mounted.current=false;controller.abort();clearInterval(timer);};
  },[kbId]);
  async function perform(path:string,message:string,isBuild=false){
    setBusy(true);setError('');setNotice('');
    try{const result=await ragRequest<{status?:string}>(path,{method:'POST'});if(!mounted.current)return;const next=await ragRequest<IndexState>(`/knowledge-bases/${encodeURIComponent(kbId)}/indexes`);if(mounted.current){setIndexes(next);setNotice(isBuild?publicationSubmissionMessage(result?.status??''):message);onPublished?.();}}
    catch(issue){if(mounted.current){setError(issue instanceof Error?issue.message:'操作失败，请重试');if(issue instanceof KnowledgeApiError&&[401,403,404,410].includes(issue.status))setIndexes(null);}}
    finally{if(mounted.current)setBusy(false);}
  }
  const state=indexes?publicationState(indexes):null;
  return <section className="knowledge-publication" aria-label="问答资料发布"><div className="publication-heading"><div><h2>问答资料</h2><p>{state?.label??'正在读取发布状态…'}</p></div>{canWrite&&<Button disabled={busy||!indexes||state?.building} onClick={()=>void perform(`/knowledge-bases/${encodeURIComponent(kbId)}/indexes`,'',true)}><RefreshCw size={16}/>{busy?'正在提交…':state?.building?'正在更新…':state?.ready?'更新问答资料':'准备问答资料'}</Button>}</div><p className="publication-note">上传内容解析完成后，需准备问答资料才能用于回答。更新会在后台读取资料并调用已配置的模型，已发布版本仍可继续使用。若任务持续排队，请联系管理员检查资料构建执行器；模型未配置时，请先在管理与设置中配置并应用。可离开此页，在任务中心或返回知识库跟踪进度。</p>{onNavigate&&<div className="publication-next">{state?.ready&&<Button onClick={()=>onNavigate({view:'chat',library:kbId})}>使用此知识库提问</Button>}<Button variant="outline" onClick={()=>onNavigate({view:'tasks'})}>查看处理任务</Button><small>{state?.ready?'问答资料已发布。提问后点击回答中的来源编号，即可核对原文与相关图谱。':'解析完成不代表可以问答，请等待问答资料发布成功。'}</small></div>}{error&&<p className="km-error" role="alert">{error}</p>}{notice&&<p className="km-notice" role="status">{notice}</p>}{!!indexes?.items.length&&<details><summary>发布记录与版本</summary><div className="km-table-scroll"><table className="km-table"><thead><tr><th>版本</th><th>状态</th><th>资料</th><th>操作</th></tr></thead><tbody>{indexes.items.map((item,index)=><tr key={item.id}><td>{index===0?'最近版本':`历史版本 ${index}`}<small>{item.id===indexes.active_revision?'当前问答使用':null}</small></td><td>{statusNames[item.status]??'状态待确认'}</td><td>{item.documents} 份文档</td><td>{canWrite&&item.job_id&&['failed','cancelled'].includes(item.status)&&<Button variant="outline" disabled={busy} onClick={()=>void perform(`/jobs/${encodeURIComponent(item.job_id)}/retry`,'已请求重试准备任务。')}>重试准备</Button>}{canWrite&&item.status==='ready'&&item.id!==indexes.active_revision&&<Button variant="outline" disabled={busy} onClick={()=>{if(window.confirm('将后续问题切换到此资料版本？已有回答仍保留原来的来源版本。'))void perform(`/knowledge-bases/${encodeURIComponent(kbId)}/indexes/${encodeURIComponent(item.id)}/activate`,'已切换当前问答资料版本。');}}>用于后续问答</Button>}{canWrite&&item.id!==indexes.active_revision&&['failed','cancelled','superseded','invalidated'].includes(item.status)&&<Button variant="ghost" disabled={busy} onClick={()=>{if(window.confirm('清理此过期版本的派生索引？原件仍保留，但依赖该版本的历史来源可能无法再打开。'))void perform(`/indexes/${encodeURIComponent(item.id)}/cleanup`,'已提交过期版本清理。');}}>清理版本</Button>}</td></tr>)}</tbody></table></div></details>}</section>;
}
