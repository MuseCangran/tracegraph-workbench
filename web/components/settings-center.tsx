'use client';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertCircle, Check, ChevronRight, Clock3, History, LockKeyhole, RefreshCw, Search, Settings2, ShieldCheck } from 'lucide-react';
import { settingsRequest, SettingsApiError, type SettingsSchema, type SettingsSnapshot, type SettingsValidation, type SettingsChange, type SettingsPayload, type RestoreDraft, type SettingsDiff } from '@/lib/settings-api';
import { modelSetupRows, stageSiliconFlowKey, matchesSetting, mergeSettingsDraft, extractionInheritanceChanged, settingsApplyLabel, settingsPatch, readQueryDefaults, updateQueryDefaults, type SettingField, type SettingValue, type SettingValues, type SecretIntents } from '@/lib/settings-draft';
import type { ProductLocation } from '@/lib/product-navigation';
import '@/app/settings.css';

const roleNames:Record<string,string> = {chat:'回答',extraction:'资料理解',embedding:'向量检索',rerank:'结果排序',vision:'图片理解'};
const categoryDescriptions:Record<string,string> = {'模型与连接':'为不同任务选择合适的模型，密钥始终以隐藏方式保存。','回答偏好':'调整新问题的默认回答方式。','资料处理':'调整新上传资料的读取与分段方式。','知识组织':'设置资料如何形成可用于问答的知识。','访问与安全':'管理访问边界和使用额度。','存储与服务':'查看服务连接和存储位置，维护项不会直接修改运行配置。'};
const displayValue = (value:unknown) => value == null || value === '' ? '未设置' : typeof value === 'boolean' ? value?'开启':'关闭' : typeof value === 'object' ? JSON.stringify(value) : String(value);
const shortRevision = (revision:string|null|undefined) => revision ? revision.slice(0,12) : '尚未确认';

export function SettingsCenter({onDirtyChange,onNavigate}:{onDirtyChange?:(dirty:boolean)=>void;onNavigate?:(location:ProductLocation)=>void}) {
  const [schema,setSchema] = useState<SettingsSchema|null>(null);
  const [snapshot,setSnapshot] = useState<SettingsSnapshot|null>(null);
  const [values,setValues] = useState<SettingValues>({});
  const [secrets,setSecrets] = useState<SecretIntents>({});
  const [category,setCategory] = useState('overview');
  const [role,setRole] = useState('chat');
  const [sharedKey,setSharedKey] = useState('');
  const [query,setQuery] = useState('');
  const [conflicts,setConflicts] = useState<string[]>([]);
  const [validation,setValidation] = useState<SettingsValidation|null>(null);
  const [history,setHistory] = useState<SettingsChange[]>([]);
  const [historyTotal,setHistoryTotal] = useState(0);
  const [error,setError] = useState('');
  const [notice,setNotice] = useState('');
  const [loading,setLoading] = useState(true);
  const [busy,setBusy] = useState(false);
  const [denied,setDenied] = useState(false);
  const [inheritExtraction,setInheritExtraction] = useState(false);
  const [inheritanceConflict,setInheritanceConflict] = useState(false);
  const [independentExtraction,setIndependentExtraction] = useState(false);
  const requestId = useRef<string|null>(null);
  const latestState = useRef({schema,snapshot,values,secrets,conflicts,inheritExtraction});
  latestState.current={schema,snapshot,values,secrets,conflicts,inheritExtraction};
  const fields = useMemo(() => (schema?.fields??[]).map(field => ({...field,locked_reason:snapshot?.field_sources[field.key]?.locked_reason??field.locked_reason})),[schema,snapshot]);
  const changes = useMemo(() => settingsPatch(snapshot?.values??{},values,secrets,fields),[snapshot,values,secrets,fields]);
  const dirtyCount=Object.keys(changes.patch).length+Object.keys(changes.secrets).length+(inheritExtraction?1:0);
  const dirty = dirtyCount>0;
  const hasUnsavedInput=dirty||!!sharedKey;
  const reportError = useCallback((issue:unknown) => {
    if(issue instanceof SettingsApiError && (issue.status===401 || issue.status===403)) {
      setSharedKey('');setDenied(true);setSnapshot(null);setValues({});setSecrets({});setValidation(null);setHistory([]);setConflicts([]);setInheritanceConflict(false);setInheritExtraction(false);
    }
    setError(issue instanceof Error?issue.message:'配置操作未完成');
  },[]);
  const receiveSnapshot = useCallback((next:SettingsSnapshot, force=false) => {
    const current=latestState.current;
    if(next.sync_status!=='synced'&&current.snapshot) {
      setSnapshot({...next,base_revision:current.snapshot.base_revision,persisted_revision:current.snapshot.persisted_revision,values:current.snapshot.values,secrets:current.snapshot.secrets,field_sources:current.snapshot.field_sources});
      setValidation(null);return;
    }
    if(!force && current.snapshot && next.base_revision!==current.snapshot.base_revision) {
      const merge=mergeSettingsDraft(current.snapshot.values,current.values,next.values,current.secrets,current.schema?.fields??[]);
      if(current.inheritExtraction && extractionInheritanceChanged(current.snapshot.values,next.values,current.snapshot.secrets,next.secrets)) setInheritanceConflict(true);
      setValues(merge.values);
      setConflicts([...new Set([...current.conflicts,...merge.conflicts])]);
      setNotice(merge.conflicts.length?'配置文件已更新，请处理重叠修改。':'配置文件已更新，未冲突的修改已合并。');
      setValidation(null);requestId.current=null;
    } else if(force || !current.snapshot) {
      setSharedKey('');setValues(next.values);setSecrets({});setConflicts([]);setValidation(null);setInheritExtraction(false);setInheritanceConflict(false);setIndependentExtraction(false);requestId.current=null;
    }
    setSnapshot(next);
  },[]);
  useEffect(() => {
    let active=true;
    const controller=new AbortController();
    Promise.all([settingsRequest<SettingsSchema>('/schema',{signal:controller.signal}),settingsRequest<SettingsSnapshot>('',{signal:controller.signal})])
      .then(([nextSchema,next])=>{if(active){setSchema(nextSchema);receiveSnapshot(next,true);}})
      .catch(issue=>{if(active)reportError(issue);}).finally(()=>{if(active)setLoading(false);});
    return()=>{active=false;controller.abort();};
  },[receiveSnapshot,reportError]);
  useEffect(() => {
    if(!schema || denied)return;
    let active=true;
    const controller=new AbortController();
    const timer=window.setInterval(()=>{
      if(document.hidden || busy)return;
      settingsRequest<SettingsSnapshot>('',{signal:controller.signal}).then(next=>{if(active)receiveSnapshot(next);}).catch(issue=>{if(active)reportError(issue);});
    },5000);
    return()=>{active=false;controller.abort();window.clearInterval(timer);};
  },[schema,denied,busy,receiveSnapshot,reportError]);
  useEffect(()=>{onDirtyChange?.(hasUnsavedInput);return()=>onDirtyChange?.(false);},[hasUnsavedInput,onDirtyChange]);
  useEffect(()=>{
    if(!hasUnsavedInput)return;
    const warn=(event:BeforeUnloadEvent)=>{event.preventDefault();event.returnValue='';};
    window.addEventListener('beforeunload',warn);return()=>window.removeEventListener('beforeunload',warn);
  },[hasUnsavedInput]);
  useEffect(()=>{
    if(category!=='history' || denied)return;
    let active=true;
    settingsRequest<{items:SettingsChange[];total:number}>('/history').then(result=>{if(active){setHistory(result.items);setHistoryTotal(result.total);}}).catch(issue=>{if(active)reportError(issue);});
    return()=>{active=false;};
  },[category,denied,snapshot?.persisted_revision,reportError]);

  function invalidatePreview() {setValidation(null);requestId.current=null;setNotice('');}
  function edit(key:string,value:SettingValue) {setValues(current=>({...current,[key]:value}));invalidatePreview();}
  function editSecret(key:string,intent:SecretIntents[string]) {setSecrets(current=>({...current,[key]:intent}));invalidatePreview();}
  async function refresh() {
    setError('');setBusy(true);
    try{receiveSnapshot(await settingsRequest<SettingsSnapshot>());}catch(issue){reportError(issue);}finally{setBusy(false);}
  }
  function payload():SettingsPayload {
    requestId.current??=crypto.randomUUID();
    return {base_revision:snapshot!.base_revision!,request_id:requestId.current,...changes,...(inheritExtraction?{inherit_extraction:true}:{})};
  }
  async function handleFailure(issue:unknown) {
    reportError(issue);
    if(issue instanceof SettingsApiError && issue.status===409) {
      try{receiveSnapshot(issue.latest??await settingsRequest<SettingsSnapshot>());}catch(nextIssue){reportError(nextIssue);}
    }
  }
  async function validate() {
    if(!snapshot || inheritanceConflict)return;
    setBusy(true);setError('');setNotice('');
    try{setValidation(await settingsRequest<SettingsValidation>('/validate',{method:'POST',body:JSON.stringify(payload())}));}
    catch(issue){await handleFailure(issue);}finally{setBusy(false);}
  }
  async function save() {
    if(!validation?.valid || validation.maintenance_required || inheritanceConflict || !snapshot?.base_revision)return;
    setBusy(true);setError('');
    try {
      const next=await settingsRequest<SettingsSnapshot>('',{method:'PATCH',headers:{'If-Match':snapshot.base_revision},body:JSON.stringify(payload())});
      receiveSnapshot(next,true);setNotice(settingsApplyLabel(next.apply_status));
    }catch(issue){await handleFailure(issue);}finally{setBusy(false);}
  }
  async function loadHistory() {
    setBusy(true);setError('');
    try{const result=await settingsRequest<{items:SettingsChange[];total:number}>(`/history?offset=${history.length}&limit=30`);setHistory(current=>[...current,...result.items]);setHistoryTotal(result.total);}
    catch(issue){reportError(issue);}finally{setBusy(false);}
  }
  async function restore(revision:string) {
    if(hasUnsavedInput && !window.confirm('生成恢复草稿会替换当前未保存修改，是否继续？'))return;
    setBusy(true);setError('');
    try {
      const draft=await settingsRequest<RestoreDraft>('/restore-draft',{method:'POST',body:JSON.stringify({revision})});
      const next=await settingsRequest<SettingsSnapshot>();
      if(next.base_revision!==draft.base_revision)throw new Error('配置文件刚刚更新，请重新生成恢复草稿。');
      receiveSnapshot(next,true);setValues({...next.values,...draft.patch});setSecrets(draft.secrets);setNotice(['已生成恢复草稿，校验并保存后才会写入文件。',...draft.warnings].join(' '));setCategory('overview');
    }catch(issue){await handleFailure(issue);}finally{setBusy(false);}
  }
  function resolveConflict(key:string, choice:'file'|'draft') {
    if(choice==='file') {
      if(fields.find(field=>field.key===key)?.sensitive)setSecrets(current=>({...current,[key]:{intent:'keep'}}));
      else setValues(current=>({...current,[key]:snapshot?.values[key]??null}));
    }
    setConflicts(current=>current.filter(item=>item!==key));invalidatePreview();
  }
  const selectedCategory=schema?.categories.find(item=>item.id===category);
  const isModels=selectedCategory?.label==='模型与连接'||category==='models';
  const visibleFields=fields.filter(field=>matchesSetting(field,query) && (query.trim() || field.category===category) && (query.trim() || !isModels || field.key.startsWith(`WORKBENCH_${role.toUpperCase()}_`)));
  const basic=visibleFields.filter(field=>!field.advanced);
  const advanced=visibleFields.filter(field=>field.advanced);
  const disabled=busy || snapshot?.sync_status!=='synced';
  const sharingExtraction=inheritExtraction || (!!snapshot?.extraction_inherited&&!independentExtraction);

  const setupRows=modelSetupRows(values,snapshot?.secrets??{},secrets,sharingExtraction,snapshot?.values??{});
  const sharedTargets=Object.keys(stageSiliconFlowKey(values,fields,{},sharingExtraction,'eligibility-only'));

  if(loading)return <section className="settings-empty" aria-busy="true"><RefreshCw className="spin"/><h1>正在读取设置</h1><p>正在获取配置文件与应用状态。</p></section>;
  if(denied)return <section className="settings-empty"><ShieldCheck/><h1>需要系统管理员权限</h1><p>服务配置由系统管理员管理，知识库管理权限不包含此权限。</p></section>;
  if(!schema||!snapshot)return <section className="settings-empty" role="alert"><AlertCircle/><h1>设置暂不可用</h1><p>{error||'暂时无法读取配置文件。'}</p><button onClick={()=>window.location.reload()}>重新加载</button></section>;

  return <section className="settings-center" aria-label="设置中心">
    <aside className="settings-navigation">
      <h1>设置</h1>
      <label className="settings-search"><Search size={17}/><input aria-label="搜索设置项" placeholder="搜索设置项" value={query} onChange={event=>setQuery(event.target.value)}/></label>
      <nav aria-label="设置分类">{[{id:'overview',label:'设置总览'},...schema.categories.filter(item=>item.id!=='sync'&&item.id!=='history'),{id:'sync',label:'配置同步'},{id:'history',label:'变更记录'}].map(item=><button key={item.id} className={category===item.id&&!query?'is-active':''} onClick={()=>{setCategory(item.id);setQuery('');}}>{item.label}</button>)}</nav>
      <p className="settings-admin"><ShieldCheck size={15}/>系统管理员</p>
    </aside>
    <div className="settings-main">
      <header className="settings-heading"><div><h2>{query?'搜索设置':category==='overview'?'让知识助手适合你的工作':category==='sync'?'配置同步':category==='history'?'变更记录':selectedCategory?.label??'设置'}</h2><p>{query?`按中文名称或参数名称查找 · ${visibleFields.length} 项`:categoryDescriptions[selectedCategory?.label??'']??'网页与项目配置文件使用同一份设置。'}</p></div><button className="settings-icon-button" aria-label="刷新配置" disabled={busy} onClick={()=>void refresh()}><RefreshCw size={18}/></button></header>
      {error&&<div className="settings-feedback is-error" role="alert"><AlertCircle size={18}/><span>{error}</span></div>}
      {notice&&<div className="settings-feedback" role="status"><Check size={18}/><span>{notice}</span></div>}
      {snapshot.sync_status!=='synced'&&<div className="settings-feedback is-error" role="alert"><AlertCircle size={18}/><div><strong>{snapshot.sync_status==='invalid_file'?'文件有误，尚未应用':'配置文件暂不可编辑'}</strong>{snapshot.errors.map((item,index)=><p key={index}>{item.message}</p>)}</div></div>}
      {inheritanceConflict&&<section className="settings-card settings-conflicts" role="alert"><h3>资料理解配置已在文件中更新</h3><p>你的草稿将移除此角色全部独立设置。请确认是否仍要清除刚更新的配置，改为共用回答模型。</p><button onClick={()=>{setInheritExtraction(false);setIndependentExtraction(true);setInheritanceConflict(false);invalidatePreview();}}>保留文件中的独立配置</button><button onClick={()=>{setInheritanceConflict(false);invalidatePreview();}}>仍与回答模型共用</button></section>}
      {!!conflicts.length&&<section className="settings-card settings-conflicts"><h3>文件与网页有重叠修改</h3><p>选择每项要保留的内容，再重新校验。</p>{conflicts.map(key=>{const field=fields.find(item=>item.key===key);return <div className="settings-conflict" key={key}><strong>{field?.label??key}</strong><div><p>网页草稿：{field?.sensitive?'密钥修改意图（内容已隐藏）':displayValue(values[key])}</p><p>配置文件：{field?.sensitive?'密钥内容已隐藏':displayValue(snapshot.values[key])}</p></div><button onClick={()=>resolveConflict(key,'file')}>采用文件</button><button onClick={()=>resolveConflict(key,'draft')}>保留草稿</button></div>;})}</section>}
      {!query&&(category==='overview'||isModels)&&<section className="settings-card settings-first-use" aria-label="首次使用模型设置">
        <div className="settings-card-heading"><h3>第一步 · 配置模型与密钥</h3><span className="settings-status">连接未测试</span></div>
        <p>这里显示当前文件及网页草稿中的实际模型。先填写密钥，校验并保存，再到“配置同步”确认服务已应用。</p>
        <div className="settings-setup-roles">{setupRows.map(row=><button type="button" key={row.role} onClick={()=>{setCategory(schema.categories.find(item=>item.label==='模型与连接')?.id??'models');setRole(row.role);}}>
          <strong>{roleNames[row.role]}{row.inherited?' · 共用回答模型':''}</strong><span>{row.model||'尚未配置模型'}</span><small>{row.baseUrl||'尚未配置服务地址'}</small>
          <small>{row.status==='missing_configuration'?'缺少模型或地址':row.credential==='clearing'?'密钥待清除 · 未保存':row.credential==='staged'?'密钥已填入草稿 · 未保存':row.credential==='saved'?'密钥已保存 · 连接未测试':row.status==='missing_credentials'?'缺少 API Key':'未设置密钥 · 连接未测试'}{row.staged||row.role==='extraction'&&inheritExtraction?' · 有未保存修改':''}</small>
        </button>)}</div>
        <form className="settings-key-setup" onSubmit={event=>{event.preventDefault();if(disabled||!sharedKey.trim()||!sharedTargets.length)return;setSecrets(current=>stageSiliconFlowKey(values,fields,current,sharingExtraction,sharedKey));setSharedKey('');invalidatePreview();setNotice('密钥已填入网页草稿；请先校验，再保存配置。尚未调用模型，也未应用到服务。');}}>
          <label htmlFor="setup-siliconflow-key">统一填写 SiliconFlow API Key（可选）</label><div><input id="setup-siliconflow-key" type="password" autoComplete="new-password" value={sharedKey} disabled={disabled||!sharedTargets.length} onChange={event=>{setSharedKey(event.target.value);invalidatePreview();}} placeholder="输入后填入草稿，再校验并保存"/><button type="submit" disabled={disabled||!sharedKey.trim()||!sharedTargets.length}>填入草稿</button></div>
          <small>{sharedTargets.length?`将填入 ${sharedTargets.map(key=>roleNames[key.split('_')[1].toLowerCase()]).join('、')} 的可编辑密钥字段；仅适用于当前地址为 api.siliconflow.cn 的角色。`:'当前没有可统一填写的 SiliconFlow 密钥字段，请进入相应模型设置检查地址或部署锁定状态。'}共用回答模型的资料理解无需重复填写。</small>
        </form>
        <div className="settings-setup-next"><button className="settings-text-button" onClick={()=>setCategory('sync')}>第二步 · 检查配置同步 <ChevronRight size={15}/></button>{onNavigate&&<button className="settings-text-button" onClick={()=>onNavigate({view:'libraries'})}>第三步 · 创建知识库并上传资料 <ChevronRight size={15}/></button>}</div>
        <p className="settings-help">保存不代表运行服务已应用，配置完整也不代表模型连接已验证。资料解析后仍需发布问答资料，再提问并点击回答中的来源编号核对原文。</p>
      </section>}
      {!query&&category==='overview'?<>
        <section className="settings-card settings-sync-summary"><div><span className="settings-kicker">配置文件</span><h3>{snapshot.file_label}</h3><p>{snapshot.sync_status==='synced'?'网页已同步至当前文件':'文件状态待处理'}</p></div><div><span className="settings-status"><Clock3 size={15}/>{settingsApplyLabel(snapshot.apply_status)}</span><p>保存版本 <code>{shortRevision(snapshot.persisted_revision)}</code></p><button className="settings-text-button" onClick={()=>setCategory('sync')}>查看同步详情 <ChevronRight size={15}/></button></div></section>
        <div className="settings-category-grid">{schema.categories.filter(item=>item.id!=='sync'&&item.id!=='history').map(item=><button className="settings-category-card" key={item.id} onClick={()=>setCategory(item.id)}><Settings2 size={21}/><strong>{item.label}</strong><span>{categoryDescriptions[item.label]??'查看配置和更改影响。'}</span><ChevronRight size={17}/></button>)}</div>
      </>:!query&&category==='sync'?<>
        <section className="settings-card"><h3>文件与网页</h3><dl className="settings-facts"><dt>配置位置</dt><dd>{snapshot.file_label}</dd><dt>文件同步</dt><dd>{snapshot.sync_status==='synced'?'已同步':'尚未同步'}</dd><dt>已保存版本</dt><dd><code>{shortRevision(snapshot.persisted_revision)}</code></dd><dt>已生效版本</dt><dd><code>{shortRevision(snapshot.effective_revision)}</code></dd><dt>应用状态</dt><dd>{settingsApplyLabel(snapshot.apply_status)}</dd></dl><p className="settings-help">文件保存和服务应用分别确认。网页每 5 秒检查文件更新；有未保存修改时会保留草稿并提示冲突。</p></section>
        <section className="settings-card"><h3>各服务应用状态</h3>{snapshot.services.length?<div className="settings-service-list">{snapshot.services.map(service=><div key={service.name}><strong>{service.name}</strong><span>{service.status==='applied'?'已应用':service.status==='offline'?'离线':service.status==='outdated'?'仍使用旧版本':'等待服务确认'}</span><code>{shortRevision(service.effective_revision)}</code></div>)}</div>:<p>尚未收到服务的应用确认。</p>}{!snapshot.capabilities.apply&&<p className="settings-help">保存后，在项目终端执行以下受控重载命令。服务会等待当前任务结束；若仍在执行则退出并保留状态，不会强制取消。重新加载本页可核对各服务版本。</p>}{snapshot.reload_command&&<pre className="settings-help" style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}><code>{snapshot.reload_command}</code></pre>}{snapshot.last_apply?.status==='failed'&&<p className="settings-feedback is-error" role="alert">上次应用未完成（{snapshot.last_apply.error}）。请查看服务状态和日志，解决后再执行重载。保存版本不代表下一次任务已采用该版本。</p>}</section>
      </>:!query&&category==='history'?<section className="settings-card"><h3><History size={19}/>配置变更</h3>{history.length?history.map((item,index)=><details className="settings-history" key={`${item.id}-${index}`}><summary><span><strong>{item.source==='file'?'文件修改':item.source==='restore'?'恢复配置':'配置保存'}</strong><small>{new Date(item.created_at).toLocaleString('zh-CN')} · {item.actor}</small></span><span>{settingsApplyLabel(item.status)}</span></summary><DiffTable rows={item.changes}/><button disabled={busy} onClick={()=>void restore(item.revision)}>生成恢复草稿</button><p className="settings-help">仅生成配置草稿，不回退资料、数据库或已发布知识版本。</p></details>):<p className="settings-help">暂时没有可显示的变更记录。</p>}{history.length<historyTotal&&<button className="settings-text-button" disabled={busy} onClick={()=>void loadHistory()}>加载更早记录</button>}</section>:<>
        {isModels&&!query&&<div className="settings-role-tabs" role="tablist" aria-label="模型用途">{Object.entries(roleNames).map(([key,label])=><button key={key} role="tab" aria-selected={role===key} onClick={()=>setRole(key)}>{label}</button>)}</div>}
        <section className="settings-card settings-form"><div className="settings-card-heading"><h3>{isModels&&!query?`${roleNames[role]}模型`:query?'匹配的设置':selectedCategory?.label}</h3>{isModels&&<span className="settings-status">连接未测试</span>}</div>
          {isModels&&role==='extraction'&&!query&&<label className="settings-inherit"><input type="checkbox" checked={sharingExtraction} disabled={disabled} onChange={event=>{setInheritExtraction(event.target.checked&&!snapshot.extraction_inherited);setIndependentExtraction(!event.target.checked);invalidatePreview();}}/>与回答模型共用<span>{snapshot.extraction_inherited?'当前使用回答模型。选择独立模式后，请填写完整的服务连接。':'切换为共用后，保存时移除此角色全部显式覆盖。'}</span></label>}
          <div className="settings-fields">{basic.map(field=><SettingControl key={field.key} field={field} value={values[field.key]} secret={secrets[field.key]} secretSet={snapshot.secrets[field.key]?.is_set??false} source={snapshot.field_sources[field.key]?.effective_source} disabled={disabled||(sharingExtraction&&field.key.startsWith('WORKBENCH_EXTRACTION_'))} onChange={value=>edit(field.key,value)} onSecret={intent=>editSecret(field.key,intent)}/>)}</div>
          {!!advanced.length&&<details className="settings-advanced" open={query?true:undefined}><summary>高级选项 <span>{advanced.length} 项</span></summary><div className="settings-fields">{advanced.map(field=><SettingControl key={field.key} field={field} value={values[field.key]} secret={secrets[field.key]} secretSet={snapshot.secrets[field.key]?.is_set??false} source={snapshot.field_sources[field.key]?.effective_source} disabled={disabled||(sharingExtraction&&field.key.startsWith('WORKBENCH_EXTRACTION_'))} onChange={value=>edit(field.key,value)} onSecret={intent=>editSecret(field.key,intent)}/>)}</div></details>}
          {!visibleFields.length&&<p className="settings-help">没有找到匹配的设置项。</p>}
          <p className="settings-help">更改将写入项目配置文件。已有资料不会自动重处理，正在执行的任务不会因此重启。</p>
        </section>
      </>}
      {validation&&<section className="settings-card settings-preview" aria-label="配置校验结果"><h3>{validation.valid?'配置格式校验通过':'请先修正配置'}</h3><p>此校验不会调用模型或重启服务。</p>{validation.errors.map((item,index)=><p className="settings-field-error" key={index}>{fields.find(field=>field.key===item.key)?.label??item.key}：{item.message}</p>)}<DiffTable rows={validation.diff}/>{validation.impact.map((item,index)=><p className="settings-help" key={index}>{item}</p>)}{validation.maintenance_required&&<div className="settings-feedback is-warning">包含需要维护的设置，当前配置未变。请单独安排维护操作后再应用。</div>}</section>}
      <footer className="settings-save-bar"><div><strong>{sharedKey?'密钥尚未填入草稿，请先点击“填入草稿”':dirty?`有 ${dirtyCount} 项未保存修改`:'没有未保存修改'}</strong><small>{(conflicts.length||inheritanceConflict)?'请先处理文件冲突':settingsApplyLabel(snapshot.apply_status)}</small></div><div className="settings-save-actions">{hasUnsavedInput&&<button disabled={busy} onClick={()=>{if(window.confirm('放弃所有未保存修改？')){receiveSnapshot(snapshot,true);setNotice('已放弃网页草稿。');}}}>放弃修改</button>}<button disabled={!dirty||!!sharedKey||disabled||!!conflicts.length||inheritanceConflict} onClick={()=>void validate()}>{busy?'处理中…':'校验配置'}</button>{validation?.valid&&!validation.maintenance_required&&<button className="settings-primary" disabled={!dirty||!!sharedKey||disabled||!!conflicts.length||inheritanceConflict} onClick={()=>void save()}>保存配置</button>}</div></footer>
    </div>
  </section>;
}

function SettingControl({field,value,secret,secretSet,source,disabled,onChange,onSecret}:{field:SettingField;value:SettingValue|undefined;secret:SecretIntents[string]|undefined;secretSet:boolean;source:string|undefined;disabled:boolean;onChange:(value:SettingValue)=>void;onSecret:(intent:SecretIntents[string])=>void}) {
  const id=`setting-${field.key}`;
  const locked=disabled||!!field.read_only||!!field.locked_reason;
  const secretIntent=secret?.intent??'keep';
  const options=field.constraints?.options;
  return <div className={`settings-field ${field.sensitive||field.type==='json'||field.key.endsWith('_BASE_URL')?'is-wide':''}`}>
    <label htmlFor={id}>{field.label}{(field.read_only||field.locked_reason)&&<LockKeyhole size={13}/>}</label>
    {field.sensitive?<div className="settings-secret"><select id={id} aria-label={`${field.label}操作`} value={secretIntent} disabled={locked} onChange={event=>onSecret({intent:event.target.value as 'keep'|'replace'|'clear'})}><option value="keep">{secretSet?'已设置 · 保留现有密钥':'未设置 · 保持不变'}</option><option value="replace">更换密钥</option><option value="clear">清除密钥</option></select>{secretIntent==='replace'&&<input type="password" autoComplete="new-password" aria-label={`新的${field.label}`} placeholder="输入新密钥" value={secret?.value??''} disabled={locked} onChange={event=>onSecret({intent:'replace',value:event.target.value})}/>} {secretIntent==='clear'&&<p className="settings-field-error">保存后将移除此密钥。</p>}</div>
    :field.key==='WORKBENCH_QUERY_DEFAULTS_JSON'?<QueryDefaultsControl id={id} value={String(value??'')} disabled={locked} onChange={onChange}/>:field.type==='json'?<textarea id={id} spellCheck={false} rows={6} value={String(value??'')} disabled={locked} onChange={event=>onChange(event.target.value)} placeholder={field.default==null?'':String(field.default)}/>
    :field.type==='boolean'?<select id={id} value={value==null?'':String(value)} disabled={locked} onChange={event=>onChange(event.target.value===''?null:event.target.value==='true')}><option value="">使用默认值</option><option value="true">开启</option><option value="false">关闭</option></select>
    :options?.length?<select id={id} value={String(value??'')} disabled={locked} onChange={event=>onChange(event.target.value||null)}><option value="">使用默认值</option>{options.map(option=>typeof option==='string'?<option key={option} value={option}>{option}</option>:<option key={option.value} value={option.value}>{option.label}</option>)}</select>
    :<input id={id} type={field.type==='number'?'number':'text'} value={value==null?'':String(value)} disabled={locked} min={field.constraints?.min} max={field.constraints?.max} step="any" autoComplete="off" placeholder={field.default==null?'使用默认值':String(field.default)} onChange={event=>onChange(event.target.value===''?null:field.type==='number'?Number(event.target.value):event.target.value)}/>}
    {field.locked_reason?<small>{field.locked_reason}</small>:field.impact?<small>{field.impact}</small>:null}
    {field.advanced&&<small className="settings-field-meta"><code>{field.key}</code> · {source==='file'?'来自配置文件':source==='deployment'?'由部署管理':'默认值'}</small>}
  </div>;
}
function DiffTable({rows}:{rows:SettingsDiff[]}) {
  return rows.length?<div className="settings-table-wrap"><table><thead><tr><th>设置项</th><th>原值</th><th>新值</th></tr></thead><tbody>{rows.map(row=><tr key={row.key}><th scope="row">{row.label}</th><td>{row.sensitive?'已隐藏':displayValue(row.before)}</td><td>{row.sensitive?'密钥已修改（内容隐藏）':displayValue(row.after)}</td></tr>)}</tbody></table></div>:null;
}

function QueryDefaultsControl({id,value,disabled,onChange}:{id:string;value:string;disabled:boolean;onChange:(value:SettingValue)=>void}) {
  const parsed=readQueryDefaults(value);
  const change=(patch:Record<string,unknown>)=>onChange(updateQueryDefaults(value,patch));
  return <div className="settings-query-defaults">
    {parsed?<><label htmlFor={`${id}-profile`}>默认回答模式</label><select id={`${id}-profile`} disabled={disabled} value={String(parsed.retrieval.profile??'standard')} onChange={event=>change({profile:event.target.value})}><option value="fast">快速 · 适合简单问题</option><option value="standard">自动 · 适合日常提问</option><option value="deep">深入 · 适合多步梳理</option>{parsed.retrieval.profile==='legacy'&&<option value="legacy">原始策略</option>}</select>
      <div className="settings-preference-switches">{([['graph','图谱辅助','结合资料中的知识关系'],['verify','核对来源','在回答过程中检查来源支持'],['rewrite','保留上下文','结合前文理解本次提问']] as const).map(([key,label,hint])=><label key={key}><input type="checkbox" disabled={disabled} checked={Boolean(parsed.retrieval[key])} onChange={event=>change({[key]:event.target.checked})}/><span><strong>{label}</strong><small>{hint}</small></span></label>)}</div></>:<p className="settings-field-error">请先修正高级配置的 JSON 格式。</p>}
    <details><summary>高级回答与检索参数</summary><label htmlFor={id} className="settings-help">分别保存检索策略与 Agent 参数；服务端会校验字段及跨项约束。</label><textarea id={id} disabled={disabled} value={value} spellCheck={false} rows={8} onChange={event=>onChange(event.target.value)}/></details>
  </div>;
}
