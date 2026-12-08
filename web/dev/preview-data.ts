/** Read-only synthetic fixtures, served only by the opt-in Vite development plugin. */
const createdAt = '2026-11-13T08:00:00Z';
const libraries = [
  {id:'preview-library',name:'产品与使用指南',role:'admin'},
  {id:'preview-team',name:'团队协作资料',role:'reader'},
];
const run = {
  id:'preview-run',conversation_id:'preview-conversation',question:'团队成员如何一起使用知识库？',
  status:'answered',answer:'## 在同一个知识空间里协作\n\n管理员可以创建知识库、上传资料，并为成员分配权限：\n\n- **阅读者**：查阅资料、提问和查看来源。\n- **编辑者**：补充资料、更新文档并构建索引。\n- **管理员**：管理知识库及成员权限。\n\n资料构建完成后，团队成员可以基于同一份资料提问，并通过引用回到原文。[Epreview]\n\n> 这是用于查看界面效果的演示回答，没有调用模型。',
  citations:['Epreview'],scope:{user_id:'preview-user',revisions:{'preview-library':'preview-revision'},permission_epochs:{'preview-library':1}},
  verification:{status:'not_run'},usage:{},config:{retrieval:{}},
  context_bundle:{evidence_ids:['Epreview'],omitted:[]},created_at:createdAt,
};
const version = {id:'preview-version',number:1,status:'parsed',byte_size:1460,sha256:'preview-only',parser_version:'preview',created_at:createdAt};
const job = {id:'preview-job',status:'succeeded',stage:'completed',attempt_count:1,cancel_requested:false,error_message:null,attempts:[]};
const excerpt = '知识库管理员可为已有账号分配阅读者、编辑者、管理员权限。成员在已发布的知识库中提问，并通过引用查看资料来源。本段为合成演示资料。';
const tasks = [
  {id:run.id,kind:'query',title:run.question,status:'answered',stage:'answered',created_at:createdAt,finished_at:createdAt,cancel_requested:false,can_cancel:false,result:{answer:run.answer,citations:run.citations},error:null,links:{conversation_id:run.conversation_id}},
  {id:job.id,kind:'ingestion',title:'产品与使用指南 · 资料构建',status:'succeeded',stage:'completed',created_at:createdAt,finished_at:createdAt,cancel_requested:false,can_cancel:false,result:{kind:'ingest',document_version_id:version.id},error:null,links:{kb_id:'preview-library'}},
];
const nodes = [
  {id:'knowledge',kind:'entity',label:'团队知识库',title:'团队知识库',type:'产品',description:'供团队共享资料的知识空间',degree:1,community:0,source_ids:['Epreview'],text_unit_ids:['Epreview']},
  {id:'member',kind:'entity',label:'成员权限',title:'成员权限',type:'概念',description:'阅读者、编辑者、管理员',degree:1,community:0,source_ids:['Epreview'],text_unit_ids:['Epreview']},
];
const edge = {id:'preview-relation',source:'knowledge',target:'member',relation_label:'按角色授权',description:'团队知识库按成员角色授予权限',weight:1,association_only:true,evidence_groups:[['Epreview']],evidence_status:'cited',origin:'演示资料',path_id:'preview-path',conditions:{},exceptions:[],polarity:'positive',unit:'',business_version:'演示',applicability:'applicable',text_unit_ids:['Epreview']};
const settings = {
  base_revision:'preview-revision',persisted_revision:'preview-revision',effective_revision:null,
  values:{WORKBENCH_CHAT_MODEL:'演示预览 · 尚未连接模型',WORKBENCH_CHAT_BASE_URL:''},secrets:{},field_sources:{},
  sync_status:'synced',apply_status:'preview',file_label:'演示配置（不读取本机配置）',services:[],errors:[],capabilities:{probe:false,apply:false},
};
const fields = ['WORKBENCH_CHAT_MODEL','WORKBENCH_CHAT_BASE_URL'].map((key,index)=>({key,label:index?'模型服务地址':'模型名称',category:'models',type:'string',default:'',sensitive:false,read_only:true,locked_reason:'演示预览中不连接或修改模型配置',constraints:{},dependencies:[],apply_policy:'reload',impact:'仅用于界面展示',supported_role:'chat',source_binding:'preview',advanced:false}));

export function previewResponse(method:string, url:string): {status:number;body:unknown} {
  const path=new URL(url,'http://preview.local').pathname;
  if(method!=='GET') return {status:405,body:{detail:'当前为只读演示预览。实际上传、提问、保存设置和任务操作需要启动后端。'}};
  let body:unknown;
  if(path==='/api/session') body={id:'preview-user',email:'preview@example.test',preview:true};
  else if(path==='/api/knowledge-bases') body=libraries;
  else if(path==='/api/admin/settings/access') body={is_system_admin:true};
  else if(path==='/api/admin/settings/schema') body={schema_version:1,categories:[{id:'models',label:'模型与连接'}],fields};
  else if(path==='/api/admin/settings') body=settings;
  else if(path==='/api/admin/settings/history') body={items:[]};
  else if(path==='/api/rag/configuration') body={providers:Object.fromEntries(['chat','embedding','extraction','vision'].map(key=>[key,{status:'not_configured',model:'演示模式',provider:'preview'}]))};
  else if(path==='/api/rag/conversations') body=[{id:run.conversation_id,title:run.question}];
  else if(path==='/api/rag/conversations/preview-conversation') body={id:run.conversation_id,turns:[run],active_run:null};
  else if(path==='/api/conversations/preview-conversation/attachments') body=[];
  else if(path==='/api/runs/preview-run') body=run;
  else if(path==='/api/runs/preview-run/knowledge-graph') body={schema_version:'run-graph-v1',run_id:run.id,snapshot_id:'preview-snapshot',scope_revision_fingerprint:'preview-scope',status:'ready',view:'cited',nodes,edges:[edge],paths:[],sources:[{evidence_id:'Epreview',document_name:'团队协作入门.md'}],claim_links:[],truncation:{has_more:false,next_cursor:null,reason:null},summary:{visible_nodes:2,visible_edges:1,visible_sources:1}};
  else if(path==='/api/runs/preview-run/sources/Epreview') body={evidence_id:'Epreview',document_name:'团队协作入门.md',excerpt,source_kind:'text',spans:[],retrieved_by:['graph'],graph_paths:[],in_context:true,cited:true};
  else if(path==='/api/rag/graph') body={nodes,edges:[edge],communities:[],revision:'preview-revision',stats:{entities:2,relationships:1,communities:0,documents:1},metadata:{warnings:['合成演示图谱，不代表实际提取结果']}};
  else if(/^\/api\/knowledge-bases\/preview-(library|team)\/indexes$/.test(path)) body={active_revision:'preview-revision',items:[{id:'preview-revision',status:'ready',text_status:'ready',graph_status:'ready',documents:1,chunks:1,capabilities:['legacy_graph']}]};
  else if(/^\/api\/knowledge-bases\/preview-(library|team)\/documents$/.test(path)) body={items:[{id:'preview-document',name:'团队协作入门.md',version,job,query_ready:true}],total:1};
  else if(/^\/api\/knowledge-bases\/preview-(library|team)\/members$/.test(path)) body=[{user_id:'preview-user',email:'preview@example.test',role:'admin'},{user_id:'preview-editor',email:'editor@example.test',role:'editor'}];
  else if(path==='/api/document-versions/preview-version/blocks') body={document_name:'团队协作入门.md',version,chunk_count:1,total:1,items:[{id:'preview-block',kind:'paragraph',text:excerpt,locator:{line_start:1,line_end:3},quality_status:'complete'}]};
  else if(path==='/api/documents/preview-document/versions') body=[version];
  else if(path==='/api/jobs/preview-job') body=job;
  else if(path==='/api/tasks') body={items:tasks.map(task=>({...task,result:null}))};
  else if(path.startsWith('/api/tasks/')) {const task=tasks.find(item=>path===`/api/tasks/${item.kind}/${item.id}`);if(!task)return {status:404,body:{detail:'演示预览没有此任务'}};body=task;}
  else if(path==='/api/evaluation-cases') body=[];
  else if(path==='/api/health') body={mode:'enterprise',index_ready:false,synthetic:true,detail:'只读前端预览，无数据库或模型连接'};
  else return {status:404,body:{detail:'此操作未包含在前端演示中，需要启动真实后端'}};
  return {status:200,body};
}
