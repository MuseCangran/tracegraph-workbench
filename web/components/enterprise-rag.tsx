'use client';
import {runTimingLabel,runActivityLabel} from '@/lib/run-presentation';
import {useEffect,useRef,useState} from 'react';
import {Button} from '@/components/ui/button';
import {type KnowledgeBase,KnowledgeApiError} from '@/lib/knowledge-api';
import {defaultRetrieval,ragRequest,runLabels,terminal,type ContextBundle,type Diagnostics,type Evidence,type IndexState,type RAGConfiguration,type RetrievalConfig,type Run} from '@/lib/enterprise-rag';
import {engineSettings} from '@/lib/agent-config';
import {serviceUrl} from '@/lib/service';
import {MediaAttachments,type Attachment} from '@/components/media-attachments';
import {SourceReader} from '@/components/source-reader';
import {AgentRunTimeline} from '@/components/agent-run-timeline';
import {RunAnswer} from '@/components/run-answer';
import {RunKnowledgeGraph} from '@/components/run-knowledge-graph';
import {applyAgentEvent,initialAgentState,type AgentEvent} from '@/lib/agent-events';
import {acceptedRunSnapshot,readRunStatus,chatPrerequisites,followRestoredRun,type RuntimeCapabilities,conversationScope,shouldSendQuestion,retrievalDefaults} from '@/lib/run-presentation';
import {TaskRequestScope} from '@/lib/task-center';
import type {ProductLocation} from '@/lib/product-navigation';
import '@/app/run-graph.css';

type Props={initialKbId?:string;conversationId?:string;onConversationChange?:(id?:string)=>void;onConversationsChange?:()=>void;isCurrentView?:()=>boolean;onNavigate?:(location:ProductLocation)=>void};
const initialConfig:RetrievalConfig={...defaultRetrieval,profile:'standard',max_model_calls:14,max_tool_calls:12,max_rounds:3,deadline_seconds:180,verify:true};
export function EnterpriseRag({initialKbId,conversationId,onConversationChange,onConversationsChange,isCurrentView,onNavigate}:Props) {
  const [kbs,setKbs]=useState<KnowledgeBase[]>([]),[kb,setKb]=useState(initialKbId??'');
  const [indexes,setIndexes]=useState<IndexState|null>(null),[configuration,setConfiguration]=useState<RAGConfiguration|null>(null);
  const [config,setConfig]=useState<RetrievalConfig>(initialConfig),[question,setQuestion]=useState('');
  const [attachments,setAttachments]=useState<Attachment[]>([]),[uploading,setUploading]=useState(false);
  const [agent,setAgent]=useState(initialAgentState('')),[run,setRun]=useState<Run|null>(null);
  const [history,setHistory]=useState<Run[]>([]),[conversation,setConversation]=useState<string|undefined>();
  const [sourceRun,setSourceRun]=useState<Run|null>(null);
  const [diagnostics,setDiagnostics]=useState<Diagnostics|null>(null),[source,setSource]=useState<Evidence|null>(null);
  const [sourceError,setSourceError]=useState(''),[focus,setFocus]=useState(''),[graphOpen,setGraphOpen]=useState(false);
  const [readingTab,setReadingTab]=useState<'answer'|'graph'|'source'>('graph'),[readOnly,setReadOnly]=useState(false);
  const [error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false),[progress,setProgress]=useState('正在处理…');
  const [advanced,setAdvanced]=useState(false);
  const [runtime,setRuntime]=useState<RuntimeCapabilities|null>(null),[runtimeError,setRuntimeError]=useState('');
  const stream=useRef<EventSource|null>(null),pending=useRef<{key:string;body:string}|null>(null),generation=useRef(0),conversationRef=useRef<string|undefined>(undefined),sourceRequest=useRef(0),questionInput=useRef<HTMLTextAreaElement|null>(null);
  const diagnosticsOwner=useRef<Run|null>(null),diagnosticsRequest=useRef(0);
  const readingDialog=useRef<HTMLDivElement|null>(null);
  const returnFocus=useRef<HTMLElement|null>(null),defaultsLoaded=useRef(false);
  const running=!!run&&!terminal.has(run.status),locked=busy||running||uploading;
  const configurationScope=useRef(new TaskRequestScope());
  const runStatusScope=useRef(new TaskRequestScope());
  const attachmentToken=generation.current;
  const current=(token:number)=>token===generation.current&&(isCurrentView?.()??true);
  function issue(value:unknown){setError(value instanceof Error?value.message:'请求失败，请稍后重试。');}
  function clearReading(){diagnosticsRequest.current++;diagnosticsOwner.current=null;sourceRequest.current++;setSourceRun(null);setSource(null);setSourceError('');setFocus('');setGraphOpen(false);setDiagnostics(null);}
  function invalidate(){generation.current++;setBusy(false);setUploading(false);stream.current?.close();setRun(null);setHistory([]);clearReading();setAttachments([]);setAgent(initialAgentState(''));setReadOnly(true);setError('访问权限或资料版本已变化，已隐藏回答和全部来源。');}
  function denied(value:unknown){return value instanceof KnowledgeApiError&&[401,403,410].includes(value.status);}
  async function reload(){
    const request=configurationScope.current.next();
    try{const [bases,cfg]=await Promise.all([ragRequest<KnowledgeBase[]>('/knowledge-bases'),ragRequest<RAGConfiguration>('/rag/configuration')]);if(!request.isCurrent())return;setKbs(bases);setConfiguration(cfg);if(!defaultsLoaded.current){defaultsLoaded.current=true;setConfig(prior=>({...retrievalDefaults(prior,cfg.query_defaults?.retrieval??{}),...(cfg.effective_budget?.profiles.standard??{})}));}}
    catch(value){if(request.isCurrent())issue(value);}
  }
  useEffect(()=>{void reload();return()=>{configurationScope.current.cancel();runStatusScope.current.cancel();generation.current++;sourceRequest.current++;diagnosticsRequest.current++;stream.current?.close();};},[]);
  useEffect(()=>{let active=true,pending=false;const read=async()=>{if(pending)return;pending=true;try{const value=await ragRequest<RuntimeCapabilities>('/runtime/capabilities');if(active&&(isCurrentView?.()??true)){setRuntime(value);setRuntimeError('');}}catch{if(active&&(isCurrentView?.()??true))setRuntimeError('暂时无法读取运行准备状态，可在开发诊断中重试；尚未验证模型连接。');}finally{pending=false;}};void read();const timer=setInterval(()=>void read(),5000);return()=>{active=false;clearInterval(timer);};},[conversationId]);
  useEffect(()=>{
    if(!kb){setIndexes(null);return;}
    let active=true;setIndexes(null);
    const read=()=>ragRequest<IndexState>(`/knowledge-bases/${encodeURIComponent(kb)}/indexes`).then(value=>{if(active&&(isCurrentView?.()??true))setIndexes(value);}).catch(value=>{if(active&&(isCurrentView?.()??true)){if(denied(value))invalidate();else issue(value);}});
    void read();const timer=setInterval(()=>void read(),5000);return()=>{active=false;clearInterval(timer);};
  },[kb,conversationId]);
  async function chooseChat(id?:string){
    const token=++generation.current;setBusy(false);stream.current?.close();conversationRef.current=id;setConversation(id);setRun(null);setHistory([]);clearReading();setAttachments([]);setAgent(initialAgentState(''));setReadOnly(false);setError('');setNotice('');setQuestion('');setUploading(false);pending.current=null;
    if(!id)return;
    setBusy(true);
    try{const [data,bases,images]=await Promise.all([ragRequest<{turns:Run[];active_run?:Run|null}>(`/rag/conversations/${encodeURIComponent(id)}`),ragRequest<KnowledgeBase[]>('/knowledge-bases'),ragRequest<Attachment[]>(`/conversations/${encodeURIComponent(id)}/attachments`)]);if(!current(token))return;setKbs(bases);const active=data.active_run??data.turns.find(turn=>!terminal.has(turn.status));setHistory(data.turns.filter(turn=>turn.id!==active?.id));const restored=conversationScope([...data.turns,...(active?[active]:[])],bases.map(b=>b.id));setKb(restored.kb);setReadOnly(restored.readOnly);setAttachments(images.map(image=>({...image,selected:false})));if(active){setRun(active);follow(active.id);}}
    catch(value){if(current(token)){if(denied(value))invalidate();else issue(value);}}
    finally{if(current(token))setBusy(false);}
  }
  useEffect(()=>{if(conversationId!==conversationRef.current)void chooseChat(conversationId);},[conversationId]);
  async function loadRun(id:string,token=generation.current){
    try{return await readRunStatus(runStatusScope.current,()=>ragRequest<Run>(`/runs/${encodeURIComponent(id)}`),()=>current(token),next=>{setRun(next);if(terminal.has(next.status)){stream.current?.close();onConversationsChange?.();setHistory(prior=>prior.filter(turn=>turn.id!==next.id));}});}
    catch(value){if(current(token)){if(denied(value))invalidate();else issue(value);if(value instanceof KnowledgeApiError&&value.status>=400&&value.status<500&&![408,429].includes(value.status))return null;}}
  }
  function follow(id:string){
    if(!(isCurrentView?.()??true))return;
    stream.current?.close();setAgent(initialAgentState(id));const token=generation.current;
    const connection=new EventSource(serviceUrl(`/api/runs/${encodeURIComponent(id)}/events`),{withCredentials:true});stream.current=connection;
    const ownsConnection=()=>current(token)&&stream.current===connection;
    const kinds=['agent_decision','agent_observation','task_revision','agent_stopped','draft_delta','draft_reset','tool_started','tool_result','queued','run_started','tool_finished','query_prepared','task_plan','task_assessment','source_verification','self_alignment','supplement_plan','evidence_updated','context_ready','reranked','answer_draft','cancel_requested','final','tool_error','cancelled','scope_invalid'];
    kinds.forEach(kind=>connection.addEventListener(kind,event=>{
      if(!ownsConnection())return;
      let payload:Record<string,unknown>;try{payload=JSON.parse((event as MessageEvent).data);}catch{return;}
      if(kind==='scope_invalid'){invalidate();return;}
      setAgent(prior=>applyAgentEvent(prior,{...payload,kind,run_id:id,sequence:Number((event as MessageEvent).lastEventId)} as AgentEvent));
      if(['tool_started','query_prepared','evidence_updated'].includes(kind))setProgress('正在查找资料…');
      if(['draft_delta','answer_draft','context_ready'].includes(kind))setProgress('正在整理回答…');
      if(['source_verification','self_alignment'].includes(kind))setProgress('正在核对来源…');
      if(kind==='run_started')setRun(prior=>prior?{...prior,status:'running'}:prior);
      if(['final','tool_error','cancelled'].includes(kind)){connection.close();void loadRun(id,token);}
    }));
    connection.addEventListener('access_revoked',()=>{if(ownsConnection())invalidate();});
    connection.onerror=()=>{if(ownsConnection())void loadRun(id,token);};
  }
  async function submit(event:React.FormEvent){
    event.preventDefault();if(!question.trim()||locked||readOnly||(!kb&&!attachments.some(a=>a.selected)))return;
    setBusy(true);setError('');setNotice('');clearReading();setProgress('正在处理…');const token=++generation.current;stream.current?.close();
    const body=JSON.stringify({question:question.trim(),kb_ids:kb?[kb]:[],attachment_ids:attachments.filter(a=>a.selected).map(a=>a.asset_id),conversation_id:conversation,config,stream_answer:true,...engineSettings(config.profile,config.budget_policy??undefined)});
    if(pending.current?.body!==body)pending.current={key:crypto.randomUUID(),body};
    try{const result=await ragRequest<{run_id:string;conversation_id:string}>('/runs',{method:'POST',body:JSON.stringify({...JSON.parse(body),request_key:pending.current.key})});if(!current(token))return;if(run)setHistory(prior=>[...prior.filter(turn=>turn.id!==run.id),run]);const accepted=acceptedRunSnapshot(result.run_id,result.conversation_id,JSON.parse(body));setRun(accepted);conversationRef.current=result.conversation_id;setConversation(result.conversation_id);onConversationChange?.(result.conversation_id);onConversationsChange?.();setQuestion('');setAttachments(prior=>prior.map(a=>({...a,selected:false})));pending.current=null;await followRestoredRun(result.run_id,()=>loadRun(result.run_id,token),()=>current(token),follow,accepted);}
    catch(value){if(current(token))issue(value);}finally{if(current(token))setBusy(false);}
  }
  async function openSource(id:string,selectedRun=sourceRun??run){
    if(!selectedRun)return;setSourceRun(selectedRun);const token=generation.current,request=++sourceRequest.current;setSource(null);setSourceError('');setFocus(id);setReadingTab('source');returnFocus.current=document.activeElement as HTMLElement;
    try{const value=await ragRequest<Evidence>(`/runs/${encodeURIComponent(selectedRun.id)}/sources/${encodeURIComponent(id)}`);if(current(token)&&request===sourceRequest.current)setSource(value);}
    catch(value){if(!current(token)||request!==sourceRequest.current)return;if(denied(value))invalidate();else setSourceError('暂时无法读取此来源，请重试。');}
  }
  async function openTurn(turn:Run,graph=false,id?:string){
    clearReading();setSourceRun(turn);setGraphOpen(graph);setReadingTab(graph?'graph':'source');if(id)await openSource(id,turn);
  }
  async function loadDiagnostics(){
    if(!run)return;const owner=run,token=generation.current,request=++diagnosticsRequest.current;
    try{const value=await ragRequest<Diagnostics>(`/runs/${owner.id}/retrieval`);if(!current(token)||request!==diagnosticsRequest.current)return;diagnosticsOwner.current=owner;setDiagnostics(value);}
    catch(value){if(!current(token)||request!==diagnosticsRequest.current)return;if(denied(value))invalidate();else issue(value);}
  }
  async function ensureConversation(){
    if(conversationRef.current)return conversationRef.current;
    const token=generation.current;const value=await ragRequest<{id:string}>('/conversations',{method:'POST'});if(!current(token))throw new Error('已离开此会话，请在当前会话重新添加图片。');conversationRef.current=value.id;setConversation(value.id);onConversationChange?.(value.id);onConversationsChange?.();return value.id;
  }
  function chooseProfile(profile:'fast'|'standard'|'deep'){
    const supplied=configuration?.effective_budget?.profiles[profile];
    if(supplied){setConfig(prior=>({...prior,...supplied,profile,verify:true,self_alignment:profile==='deep'&&prior.self_alignment}));return;}
    const limits={fast:[6,6,2,120],standard:[14,12,3,180],deep:[24,20,4,300]}[profile];setConfig(prior=>({...prior,profile,max_model_calls:limits[0],max_tool_calls:limits[1],max_rounds:limits[2],deadline_seconds:limits[3],verify:true,self_alignment:profile==='deep'&&prior.self_alignment}));
  }
  function closeReading(){clearReading();returnFocus.current?.focus();}
  function answer(turn:Run){return <><div className="run-question">{turn.question}</div><article className="run-answer"><div className="run-answer-heading"><strong>回答</strong><span>{runActivityLabel(turn)??(terminal.has(turn.status)?(runLabels[turn.status]??'回答未完成'):progress)}</span></div><RunTiming run={turn}/><RunAnswer answer={turn.answer??(agent.runId===turn.id&&agent.text?agent.text:progress)} citations={turn.citations} onSource={id=>void openTurn(turn,false,id)}/>{turn.status!=='answered'&&<p className="answer-state">{terminal.has(turn.status)?'此回答未完整完成，请结合来源核对。':'正在整理，尚非最终回答。'}</p>}<div className="run-answer-actions"><button disabled={!turn.answer} onClick={()=>void navigator.clipboard.writeText(turn.answer??'').then(()=>setNotice('已复制回答')).catch(()=>setNotice('复制失败，可选中回答文字复制。'))}>复制回答</button><button onClick={()=>{returnFocus.current=document.activeElement as HTMLElement;void openTurn(turn,true);}}>相关图谱</button></div>{!!turn.citations.length&&<section className="run-reference-list" aria-label="参考资料"><h3>参考资料</h3>{turn.citations.map((id,index)=><button key={id} aria-pressed={source?.evidence_id===id} onClick={()=>void openTurn(turn,false,id)}><span>{index+1}</span>{source?.evidence_id===id?source.document_name:`来源 ${index+1}`}</button>)}</section>}</article></>;}
  useEffect(()=>{
    if(!graphOpen)return;
    const dialog=readingDialog.current;if(!dialog)return;
    const first=dialog.querySelector<HTMLButtonElement>('button');first?.focus();
    const keydown=(event:KeyboardEvent)=>{
      if(event.key==='Escape'){event.preventDefault();closeReading();return;}
      if(event.key!=='Tab')return;
      const available=Array.from(dialog.querySelectorAll<HTMLElement>('button:not([disabled]),a[href],select,textarea,input:not([disabled]),[tabindex="0"]')).filter(element=>element.getClientRects().length>0);
      if(!available.length)return;
      const first=available[0],last=available[available.length-1];
      if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}
      else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}
    };
    dialog.addEventListener('keydown',keydown);return()=>dialog.removeEventListener('keydown',keydown);
  },[graphOpen]);
  const prerequisites=chatPrerequisites({runtime,kb,indexes,hasLibraries:kbs.length>0,mode:config.mode});
  const readingRun=sourceRun??run;
  const turns=[...history.filter(turn=>turn.id!==run?.id),...(run?[run]:[])];
  return <section className={`rag-surface product-chat ${graphOpen?'has-reading-space':''}`}>
    {error&&<p className="rag-error" role="alert">{error}</p>}{notice&&<p className="chat-notice" role="status">{notice}</p>}
    {runtimeError&&<p className="chat-input-hint" role="status">{runtimeError}</p>}
    {!!prerequisites.length&&<aside className="chat-notice" aria-label="开始问答前的准备">{prerequisites.map(item=><p key={item.kind}>{item.message} <button type="button" onClick={()=>onNavigate?.(item.destination)}>{item.action}</button></p>)}</aside>}
    {(busy||running)&&<p className="chat-input-hint" role="status">{busy&&!running?'正在提交请求。可切换页面；服务器接收后可从最近对话或任务中心查看。':'任务保存在服务器，可切换页面；返回此对话或任务中心查看进度。'}<button onClick={()=>onNavigate?.({view:'tasks'})}>打开任务中心</button></p>}
    <div className="chat-top-controls"><label>当前资料<select aria-label="问答知识库" value={kb} disabled={locked} onChange={event=>{const next=event.target.value;void chooseChat();setKb(next);onConversationChange?.();setNotice('已切换资料，开启新对话。');}}><option value="">仅使用本次图片</option>{kbs.map(base=><option key={base.id} value={base.id}>{base.name}</option>)}</select></label>{kb&&<span>{indexes?.active_revision?'可用于问答':indexes?.items.some(item=>['queued','building'].includes(item.status))?'正在准备资料':'尚未发布问答资料'}</span>}<button onClick={()=>setAdvanced(value=>!value)} aria-expanded={advanced}>高级工具</button></div>
    {!turns.length&&<div className="chat-welcome"><span className="chat-welcome-icon">✦</span><h1>从资料中，找到你的答案</h1><p>配置模型 → 创建知识库 → 上传并解析 → 发布问答资料 → 提问 → 点击来源编号核对原文。</p><div className="chat-suggestions">{['总结资料的核心内容','比较资料中的不同观点','梳理关键概念及其关系'].map(text=><button key={text} onClick={()=>{if(!question.trim())setQuestion(text);questionInput.current?.focus();}}>{text}<span>↗</span></button>)}</div></div>}
    <div className="chat-turns">{turns.map(turn=><div key={turn.id}>{answer(turn)}</div>)}</div>
    {readOnly&&<p className="rag-error">此历史会话的资料范围无法恢复。请选择资料，开始新对话。</p>}
    <form className="chat-composer" onSubmit={submit}><label htmlFor="rag-question" className="sr-only">向资料提问</label><textarea ref={questionInput} id="rag-question" value={question} onChange={event=>setQuestion(event.target.value)} onKeyDown={event=>{if(shouldSendQuestion(event.key,event.shiftKey,event.nativeEvent.isComposing)){event.preventDefault();event.currentTarget.form?.requestSubmit();}}} placeholder="向你的资料提问…" maxLength={configuration?.effective_budget?.question_characters??2000} disabled={running||readOnly}/><MediaAttachments items={attachments} onChange={items=>{if(current(attachmentToken))setAttachments(items);}} ensureConversation={ensureConversation} disabled={locked||readOnly} kbId={kb} onBusy={value=>{if(current(attachmentToken))setUploading(value);}}/><div className="composer-bottom">{config.budget_policy&&<small>上下文 {config.context_tokens} proxy tokens · 排队最多 {configuration?.effective_budget?.queue_wait_seconds} 秒 · 执行最多 {config.deadline_seconds} 秒</small>}<label>回答模式<select aria-label="回答模式" value={config.profile==='legacy'?'standard':config.profile??'standard'} onChange={event=>chooseProfile(event.target.value as 'fast'|'standard'|'deep')} disabled={locked}><option value="fast">快速 · 适合简单问题</option><option value="standard">自动 · 适合日常提问</option><option value="deep">深入 · 适合多步梳理</option></select></label>{question.length>(configuration?.effective_budget?.question_characters??2000)-200&&<small>{question.length}/{configuration?.effective_budget?.question_characters??2000}</small>}{running?<Button type="button" variant="outline" onClick={()=>{const token=generation.current;void ragRequest(`/runs/${run.id}/cancel`,{method:'POST'}).then(()=>{if(current(token))setNotice('已请求停止，等待执行器确认；已有内容会保留。');}).catch(value=>{if(current(token))issue(value);});}}>停止回答</Button>:<Button type="submit" disabled={locked||readOnly||!question.trim()||(!kb&&!attachments.some(a=>a.selected))||(!!kb&&!indexes?.active_revision)}>{busy?'正在发送…':'发送'}</Button>}</div></form>
    {!kb&&!attachments.some(a=>a.selected)&&<p className="chat-input-hint">选择知识库或添加图片后即可提问。Enter 发送，Shift + Enter 换行。</p>}
    {advanced&&<details open className="rag-box chat-advanced"><summary>高级工具与运行诊断</summary><p>这些参数仅影响新请求。</p><div className="rag-provider-grid">{Object.entries(configuration?.providers??{}).map(([role,value])=><div key={role}><strong>{({chat:'回答模型',embedding:'向量检索',extraction:'资料理解',rerank:'结果排序',vision:'图片理解'} as Record<string,string>)[role]??role}</strong><span>{value.model??'未配置'}</span><small>{value.status==='configured_unverified'?'已配置，待验证':'未配置或暂不可用'}</small></div>)}</div><label>检索方式<select value={config.mode} disabled={locked} onChange={event=>setConfig({...config,mode:event.target.value as RetrievalConfig['mode']})}><option value="hybrid">混合检索</option><option value="bm25">关键词检索</option><option value="dense">向量检索</option></select></label><label><input type="checkbox" checked={config.graph} disabled={locked} onChange={event=>setConfig({...config,graph:event.target.checked,graph_strategy:'og_domain',selection_strategy:'task_path_coverage'})}/>图谱辅助</label><label><input type="checkbox" checked={config.verify} disabled={locked} onChange={event=>setConfig({...config,verify:event.target.checked,...(!event.target.checked?{source_verification:false,self_alignment:false}:{})})}/>核对来源</label><AgentRunTimeline tools={agent.tools}/>{run&&<Button variant="outline" onClick={()=>void loadDiagnostics()}>读取本轮检索诊断</Button>}{diagnostics&&<RetrievalInspector diagnostics={diagnostics} openSource={id=>openSource(id,diagnosticsOwner.current)}/>}</details>}
    {!graphOpen&&(source||sourceError)&&<aside className="chat-source-panel"><div className="source-panel-tabs"><strong>原文</strong><button onClick={()=>{setGraphOpen(true);setReadingTab('graph');}}>相关图谱</button><button onClick={closeReading}>返回回答</button></div><SourceReader key={source?.evidence_id??sourceError} source={source} error={sourceError} onClose={closeReading}/></aside>}
    {graphOpen&&readingRun&&<div ref={readingDialog} className="run-reading-space" role="dialog" aria-modal="true" aria-label="回答相关图谱与原文"><header className="reading-header"><button onClick={closeReading}>← 返回对话</button><strong>本次回答的来源</strong><small>引用、知识关系与原文</small></header><nav className="reading-tabs" aria-label="来源空间标签">{([['answer','回答'],['graph','图谱'],['source','原文']] as const).map(([tab,label])=><button key={tab} aria-pressed={readingTab===tab} onClick={()=>setReadingTab(tab)}>{label}</button>)}</nav><div className="reading-columns"><section data-reading-tab="answer" className={readingTab==='answer'?'is-active':''}><h2>回答</h2><RunAnswer answer={readingRun.answer??'正在整理回答…'} citations={readingRun.citations} onSource={id=>void openSource(id)}/><div className="run-reference-list">{readingRun.citations.map((id,index)=><button key={id} onClick={()=>void openSource(id)}>来源 {index+1}</button>)}</div></section><div data-reading-tab="graph" className={readingTab==='graph'?'is-active':''}><RunKnowledgeGraph key={readingRun.id} runId={readingRun.id} focus={focus} onSource={id=>void openSource(id)} onInvalidated={invalidate}/></div><aside data-reading-tab="source" className={readingTab==='source'?'is-active':''}>{source||sourceError?<SourceReader key={source?.evidence_id??sourceError} source={source} error={sourceError} onClose={()=>{setSource(null);setSourceError('');setReadingTab('graph');}}/>:<div className="run-graph-empty"><h3>查看原文</h3><p>点击引用编号或选择关系，逐份核对完整证据组。</p></div>}</aside></div></div>}
  </section>;
}
function RetrievalInspector({diagnostics,openSource}:{diagnostics:Diagnostics;openSource:(id:string)=>Promise<void>}) {
  const context: Partial<ContextBundle> = diagnostics.context_bundle;
  return <div className="rag-box"><h2>检索与证据诊断</h2><div className="rag-table-wrap"><table><thead><tr><th>原始通道 / 轮次</th><th>查询</th><th>候选</th><th>耗时</th></tr></thead><tbody>{diagnostics.raw_events.map((e,i) => <tr key={i}><td>{e.channel} / {e.round}</td><td>{e.query}</td><td>{e.hits.length}</td><td>{e.elapsed_ms.toFixed(1)} ms</td></tr>)}</tbody></table></div>
    <div className="rag-table-wrap"><table><thead><tr><th>原文</th><th>召回 / 回填</th><th>进入上下文</th><th>最终引用</th></tr></thead><tbody>{diagnostics.evidence.map(e => <tr key={e.evidence_id}><td><button onClick={() => void openSource(e.evidence_id)}>{e.document_name} · {e.evidence_id.slice(0,8)}</button></td><td>{e.origin === 'parent' ? '父段落回填' : e.origin === 'adjacent' ? '相邻回填' : e.retrieved_by.join(' + ')}{e.graph_paths.length ? ` · ${e.graph_paths.length} 条图来源` : ''}</td><td>{e.in_context ? '是' : '否'}</td><td>{e.cited ? '是' : '否'}</td></tr>)}</tbody></table></div>
    <details><summary>子问题依赖、状态与来源核验</summary><pre>{JSON.stringify(diagnostics.execution_events ?? [],null,2)}</pre></details>
    <details><summary>完整证据组与路径</summary><pre>{JSON.stringify(context.selection_trace ?? [],null,2)}</pre></details>
    <details><summary>原始排名和分数</summary><pre>{JSON.stringify(diagnostics.raw_events,null,2)}</pre></details>
    <details><summary>实际模型证据 · {context.estimated_tokens ?? 0} / {context.token_budget ?? 0} token 预算 · {context.estimation ?? 'utf8_bytes_upper_bound'}</summary><small>SHA256 {context.sent_text_hash}</small><pre>{context.sent_text}</pre></details>
    {!!context.omitted?.length && <details open><summary>未进入上下文的证据</summary><pre>{JSON.stringify(context.omitted,null,2)}</pre></details>}
  </div>;
}


function RunTiming({run}:{run:Run}) {
  const [now,setNow]=useState(Date.now());
  useEffect(()=>{if(terminal.has(run.status))return;const timer=setInterval(()=>setNow(Date.now()),1000);return()=>clearInterval(timer);},[run.id,run.status]);
  return run.timing?<small className="run-timing">{runTimingLabel(run,now)}</small>:null;
}
