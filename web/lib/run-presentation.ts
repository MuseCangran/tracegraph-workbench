import type {Run,RetrievalConfig} from './enterprise-rag';
import type {TaskRequestScope} from './task-center';
export function shouldSendQuestion(key: string, shift: boolean, composing: boolean): boolean {
  return key === 'Enter' && !shift && !composing;
}
export function conversationScope(turns: {scope?: {revisions:Record<string,string>;attachment_ids?:string[]}}[], accessibleIds: string[]): {kb: string; readOnly: boolean} {
  const scope = turns.at(-1)?.scope;
  if (!scope) return {kb:'',readOnly:turns.length>0};
  const ids = Object.keys(scope.revisions);
  if (ids.length>1 || ids.some(id=>!accessibleIds.includes(id))) return {kb:'',readOnly:true};
  return {kb:ids[0] ?? '',readOnly:false};
}
export function citationNumber(href: string | undefined, citations: string[]): number {
  if (!href?.startsWith('#evidence-')) return -1;
  const id=href.slice('#evidence-'.length);
  return citations.indexOf(id);
}

export function retrievalDefaults<T extends {profile?:'legacy'|'fast'|'standard'|'deep'}>(current:T,defaults:Partial<T>):T {
  const profile=defaults.profile??current.profile??'standard';
  const [max_model_calls,max_tool_calls,max_rounds,deadline_seconds]={legacy:[6,6,2,120],fast:[6,6,2,120],standard:[14,12,3,180],deep:[24,20,4,300]}[profile];
  return {...current,max_model_calls,max_tool_calls,max_rounds,deadline_seconds,...defaults};
}

/** Only the newest status read may publish its result or error to the current view. */
export async function readRunStatus<T>(scope:TaskRequestScope,load:()=>Promise<T>,isCurrent:()=>boolean,accept:(run:T)=>void):Promise<T|undefined> {
  const request=scope.next();
  try {
    const run=await load();
    if(!request.isCurrent()||!isCurrent())return;
    accept(run);return run;
  } catch(error) {
    if(request.isCurrent()&&isCurrent())throw error;
  }
}

/** Recheck view ownership after every await before subscribing to a durable run. */
export async function followRestoredRun<T extends {status:string}>(id:string, load:()=>Promise<T|null|undefined>, isCurrent:()=>boolean, follow:(id:string)=>void, acceptedRun?:T):Promise<void> {
  if(!isCurrent())return;
  const loaded=await load();
  const run=loaded===undefined?acceptedRun:loaded;
  if(isCurrent()&&run&&['queued','running','pending'].includes(run.status))follow(id);
}

/** Keep the acknowledged request visible until a server snapshot becomes available. */
export function acceptedRunSnapshot(id:string,conversationId:string,request:{question:string;config:RetrievalConfig}):Run {
  return {id,conversation_id:conversationId,question:request.question,status:'queued',answer:null,citations:[],stop_reason:null,
    config:{retrieval:{...request.config}},verification:{},usage:null,
    context_bundle:{evidence_ids:[],sent_text:'',sent_text_hash:'',estimated_tokens:0,token_budget:request.config.context_tokens??0,omitted:[]}};
}

export type RuntimeCapabilities = {
  models: Record<string,{configured:boolean;probed?:string;status?:string}>;
  worker_status:string;
  workers?:{name:string;fresh:boolean}[];
  queues?:Record<string,{status:string}>;
};
type Prerequisite = {kind:'model'|'worker'|'publication'|'library';message:string;action:string;destination:{view:'settings'|'diagnostics'|'libraries';library?:string}};
export function chatPrerequisites({runtime,kb,indexes,hasLibraries,mode='hybrid'}:{runtime:RuntimeCapabilities|null;kb:string;indexes:{active_revision:string|null;items:{status:string}[]}|null;hasLibraries:boolean;mode?:'dense'|'bm25'|'hybrid'}):Prerequisite[] {
  const notices:Prerequisite[]=[];
  const required=[{role:'chat',label:'回答模型'},...(kb&&mode!=='bm25'?[{role:'embedding',label:'向量检索模型'}]:[])];
  const missing=required.filter(row=>runtime?.models[row.role]?.configured===false).map(row=>`${row.label}${runtime?.models[row.role]?.status?.endsWith('_missing_credentials')?'缺少 API Key':'连接或 API Key 尚未配置完整'}`);
  if(missing.length)notices.push({kind:'model',message:`${missing.join('；')}。请联系管理员在管理与设置中填写模型连接信息与密钥，保存并按指引应用。`,action:'查看模型设置',destination:{view:'settings'}});
  if(runtime&&(runtime.queues?.query?.status??runtime.worker_status)!=='recorded_fresh')notices.push({kind:'worker',message:'尚未观测到在线的问答执行器，已提交任务可能继续排队。请联系管理员启动问答执行器并查看运行诊断。',action:'查看运行诊断',destination:{view:'diagnostics'}});
  if(kb&&indexes&&!indexes.active_revision)notices.push({kind:'publication',message:indexes.items.some(item=>['queued','building'].includes(item.status))?'问答资料正在准备，发布完成后即可提问。可在任务中心跟踪进度。':'文档解析完成后仍需发布问答资料。请先上传并检查解析结果，再点击“准备问答资料”。',action:'查看资料与发布状态',destination:{view:'libraries',library:kb}});
  if(!hasLibraries&&!kb)notices.push({kind:'library',message:'先创建知识库、上传文档并准备问答资料，也可以添加会话图片进行提问。',action:'创建知识库',destination:{view:'libraries'}});
  return notices;
}


/** Restored runs use server timestamps; a lost subscription never means cancelled. */
export function runTimingLabel(run:Run,now=Date.now()):string {
  const timing=run.timing;if(!timing)return '';
  const elapsed=timing.finished_at?0:Math.max(0,(now-Date.parse(timing.observed_at))/1000);
  const queued=timing.queue_elapsed_seconds+(timing.started_at?0:elapsed);
  const executing=timing.execution_elapsed_seconds+(timing.started_at?elapsed:0);
  return `排队 ${Math.floor(queued)}${timing.queue_limit_seconds===null?'':` / ${timing.queue_limit_seconds}`} 秒 · 执行 ${Math.floor(executing)}${timing.execution_limit_seconds==null?'':` / ${timing.execution_limit_seconds}`} 秒`;
}
export function runActivityLabel(run:Run):string|undefined {
  if(run.execution_state==='awaiting_response')return '等待模型响应';
  if(run.execution_state==='blocked')return '运行受阻，详情见诊断';
  return undefined;
}
