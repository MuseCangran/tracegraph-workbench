export type SettingValue = string | number | boolean | null;
export type SecretIntent = { intent: 'keep' | 'replace' | 'clear'; value?: string };
export type SettingField = {
  key: string; label: string; category: string; type?: 'string' | 'number' | 'boolean' | 'select' | 'json';
  default?: SettingValue; sensitive?: boolean; read_only?: boolean; locked_reason?: string | null;
  advanced?: boolean; supported_role?: string; source_binding?: string;
  constraints?: { min?: number; max?: number; options?: (string | {value:string;label:string})[] };
  apply_policy?: string; impact?: string;
};
export type SettingValues = Record<string, SettingValue>;
export type SecretIntents = Record<string, SecretIntent>;

export function mergeSettingsDraft(base: SettingValues, draft: SettingValues, incoming: SettingValues, secrets: SecretIntents, fields: SettingField[]) {
  const values = {...incoming};
  const conflicts: string[] = [];
  for (const field of fields) {
    if (field.sensitive) {
      // Secret values are deliberately absent from snapshots. An external revision
      // requires a new choice instead of guessing whether a secret changed.
      if (secrets[field.key] && secrets[field.key].intent !== 'keep') conflicts.push(field.key);
      continue;
    }
    const key = field.key;
    if (draft[key] !== base[key]) {
      values[key] = draft[key] ?? null;
      if (incoming[key] !== base[key] && incoming[key] !== draft[key]) conflicts.push(key);
    }
  }
  return {values, conflicts};
}

export function settingsPatch(base: SettingValues, draft: SettingValues, intents: SecretIntents, fields: SettingField[]) {
  const patch: SettingValues = {};
  const secrets: SecretIntents = {};
  for (const field of fields) {
    if (field.read_only || field.locked_reason) continue;
    if (field.sensitive) {
      const intent = intents[field.key];
      if (intent && intent.intent !== 'keep') secrets[field.key] = intent.intent === 'replace' ? {intent:'replace', value:intent.value ?? ''} : {intent:'clear'};
    } else if (draft[field.key] !== base[field.key]) patch[field.key] = draft[field.key] ?? null;
  }
  return {patch, secrets};
}

export function matchesSetting(field: SettingField, query: string) {
  const search = query.trim().toLocaleLowerCase();
  return !search || `${field.label} ${field.key} ${field.category}`.toLocaleLowerCase().includes(search);
}

export function settingsApplyLabel(status: string) {
  return ({applied:'已应用', pending_reload:'已保存，需重新加载', pending_apply:'已保存，待应用', partial_apply:'部分服务待应用', failed_apply:'应用失败', maintenance_required:'需要维护操作'} as Record<string,string>)[status] ?? '应用状态待核对';
}

type QueryDefaults = {schema_version:number;retrieval:Record<string,unknown>;agent:Record<string,unknown>};
export function readQueryDefaults(value:string):QueryDefaults|null {
  try {
    const parsed=JSON.parse(value||'{"schema_version":1,"retrieval":{},"agent":{}}');
    if(!parsed || typeof parsed!=='object' || Array.isArray(parsed) || parsed.schema_version!==1) return null;
    if(!parsed.retrieval || typeof parsed.retrieval!=='object' || Array.isArray(parsed.retrieval) || !parsed.agent || typeof parsed.agent!=='object' || Array.isArray(parsed.agent)) return null;
    return parsed;
  } catch {return null;}
}
export function updateQueryDefaults(value:string, retrievalPatch:Record<string,unknown>):string {
  const parsed=readQueryDefaults(value);
  if(!parsed)throw new Error('请先修正高级配置的 JSON 格式。');
  const retrieval={...parsed.retrieval,...retrievalPatch};
  if(retrievalPatch.graph===true) {
    if(!retrieval.graph_strategy || retrieval.graph_strategy==='legacy') retrieval.graph_strategy='og_domain';
    if(!retrieval.selection_strategy || retrieval.selection_strategy==='legacy') retrieval.selection_strategy='task_path_coverage';
  }
  if(typeof retrievalPatch.profile==='string') {
    if(retrieval.budget_policy==='usability-v1'){
      for(const key of ['max_model_calls','max_tool_calls','max_rounds','deadline_seconds','context_tokens','top_k']) delete retrieval[key];
    }
    const limits:Record<string,Record<string,number>>={fast:{max_model_calls:6,max_tool_calls:6,max_rounds:2,deadline_seconds:120},standard:{max_model_calls:14,max_tool_calls:12,max_rounds:3,deadline_seconds:180},deep:{max_model_calls:24,max_tool_calls:20,max_rounds:4,deadline_seconds:300}};
    for(const [key,max] of Object.entries(limits[retrievalPatch.profile]??{})) {
      if(typeof retrieval[key]==='number' && retrieval[key]>max) retrieval[key]=max;
    }
    if(retrievalPatch.profile!=='deep' && retrieval.self_alignment) retrieval.self_alignment=false;
  }
  if(retrievalPatch.verify===false) {
    if(retrieval.source_verification) retrieval.source_verification=false;
    if(retrieval.self_alignment) retrieval.self_alignment=false;
  }
  return JSON.stringify({...parsed,retrieval});
}

type SecretState = Record<string,{is_set:boolean;revision?:string}>;
export function extractionInheritanceChanged(base:SettingValues,incoming:SettingValues,baseSecrets:SecretState,incomingSecrets:SecretState):boolean {
  const keys=new Set([...Object.keys(base),...Object.keys(incoming),...Object.keys(baseSecrets),...Object.keys(incomingSecrets)]);
  return [...keys].some(key=>key.startsWith('WORKBENCH_EXTRACTION_') && (
    base[key]!==incoming[key] || baseSecrets[key]?.is_set!==incomingSecrets[key]?.is_set || baseSecrets[key]?.revision!==incomingSecrets[key]?.revision
  ));
}

export const modelRoles = ['chat','extraction','embedding','rerank','vision'] as const;
function isSiliconFlow(baseUrl:string):boolean {
  try { const url=new URL(baseUrl);return url.protocol==='https:'&&url.hostname==='api.siliconflow.cn'&&!url.username&&!url.password; }
  catch {return false;}
}
/** Read masked credential metadata only; never return a credential value. */
export function modelSetupRows(values:SettingValues,savedSecrets:SecretState,intents:SecretIntents,inheritExtraction:boolean,base:SettingValues) {
  return modelRoles.map(role=>{
    const inherited=role==='extraction'&&inheritExtraction;
    const prefix=`WORKBENCH_${(inherited?'chat':role).toUpperCase()}_`;
    const model=String(values[`${prefix}MODEL`]??'').trim();
    const provider=String(values[`${prefix}PROVIDER`]??'openai').trim().toLowerCase();
    // Mirror ProviderConfig normalization for explicitly selected local runtimes.
    let baseUrl=String(values[`${prefix}BASE_URL`]??'').trim().replace(/\/+$/,'');
    if(!baseUrl)baseUrl=({ollama:'http://127.0.0.1:11434/v1',vllm:'http://127.0.0.1:8000/v1'} as Record<string,string>)[provider]??'';
    if(['ollama','vllm'].includes(provider)&&baseUrl) {try {if(new URL(baseUrl).pathname==='/')baseUrl+='/v1';} catch {/* Server validation reports malformed URLs. */}}
    let requiresKey=false;
    try {requiresKey=['api.siliconflow.cn','api.siliconflow.com'].includes(new URL(baseUrl).hostname);} catch {/* Missing configuration is shown below. */}
    const intent=intents[`${prefix}API_KEY`];
    const credential=intent?.intent==='clear'?'clearing':intent?.intent==='replace'?(intent.value?.trim()?'staged':'missing'):savedSecrets[`${prefix}API_KEY`]?.is_set?'saved':'missing';
    const status=!model||!baseUrl?'missing_configuration':requiresKey&&!['saved','staged'].includes(credential)?'missing_credentials':'ready_unverified';
    const staged=Object.keys(values).some(key=>key.startsWith(prefix)&&values[key]!==base[key])||!!(intent&&intent.intent!=='keep');
    return {role,model,baseUrl,inherited,credential,status,staged};
  });
}

export function stageSiliconFlowKey(values:SettingValues,fields:SettingField[],intents:SecretIntents,inheritExtraction:boolean,key:string):SecretIntents {
  const next={...intents};
  if(!key.trim())return next;
  for(const role of modelRoles) {
    if(role==='extraction'&&inheritExtraction)continue;
    const prefix=`WORKBENCH_${role.toUpperCase()}_`,field=fields.find(row=>row.key===`${prefix}API_KEY`);
    if(!field?.sensitive||field.read_only||field.locked_reason)continue;
    if(!String(values[`${prefix}MODEL`]??'').trim()||!isSiliconFlow(String(values[`${prefix}BASE_URL`]??'')))continue;
    next[field.key]={intent:'replace',value:key.trim()};
  }
  return next;
}
