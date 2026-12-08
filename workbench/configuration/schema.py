"""Public allowlist metadata. No live environment or secret values are read here."""
import json
from pathlib import Path

CATEGORIES = {'models':'模型与连接','answers':'回答偏好','processing':'资料处理','knowledge':'知识组织','security':'访问与安全','storage':'存储与服务','deployment':'部署与维护','evaluation':'高级评测'}
ROLE_LABELS = {'chat':'回答','extraction':'资料理解','embedding':'向量检索','rerank':'结果排序','vision':'图片理解'}
PROVIDER_FIELDS = {
    'PROVIDER': ('服务类型','select','openai',{'options':['openai','ollama','vllm']}),
    'BASE_URL': ('服务地址','string','',{}), 'MODEL': ('模型名称','string','',{}),
    'API_KEY': ('访问密钥','string','',{}), 'MODEL_REVISION': ('模型版本','string','',{}),
    'DIMENSIONS': ('向量维度','number',0,{'min':1,'max':16384}),
    'TIMEOUT': ('请求超时（秒）','number',40,{'min':1,'max':600}),
    'BATCH_SIZE': ('每批数量','number',16,{'min':1,'max':64}),
    'MAX_INPUT_BYTES': ('输入字节上限','number',24000,{'min':1}),
    'MAX_OUTPUT_TOKENS': ('输出长度上限','number',1200,{'min':1}),
    'CONNECT_RETRIES': ('连接重试次数','number',1,{'min':0,'max':1}),
    'RATE_LIMIT_RETRIES': ('限流重试次数','number',0,{'min':0,'max':5}),
    'JSON_MODE': ('结构化输出','select','json_object',{'options':['json_object','prompt']}),
    'TOKEN_PARAMETER': ('输出长度参数','select','max_tokens',{'options':['max_tokens','max_completion_tokens']}),
    'TEMPERATURE': ('采样温度','string','0',{}),
    'SEND_DIMENSIONS': ('发送向量维度','boolean',False,{}),
    'ENABLE_THINKING': ('模型思考选项','select','omit',{'options':['omit','true','false']}),
    'PRECISION': ('精度标识','string','',{}), 'QUANTIZATION': ('量化标识','string','',{}),
    'BATCH_TOKENS': ('每批词元上限','number',0,{'min':0}),
    'TOKENIZER_PATH': ('分词器位置','string','',{}),
}
OTHER_FIELDS = {
'WORKBENCH_REQUEST_POLICY_JSON':('版本化请求预算','json','',{}),
'WORKBENCH_CHUNK_CHILD_TOKENS':('子段落长度','number',1024,{'min':64}),
'WORKBENCH_CHUNK_PARENT_TOKENS':('父段落长度','number',3072,{'min':64}),
'WORKBENCH_CHUNK_CHILD_BYTES':('子段落字节上限','number',8000,{'min':256}),
'WORKBENCH_CHUNK_PARENT_BYTES':('父段落字节上限','number',16000,{'min':256}),
'WORKBENCH_MAX_UPLOAD_BYTES':('上传大小上限（字节，0 不限制）','number',0,{'min':0}),
'WORKBENCH_MEDIA_RENDER_SCALE':('页面渲染缩放','number',1.5,{'min':0.1,'max':4}),
'WORKBENCH_MEDIA_TIMEOUT_SECONDS':('资料读取超时（秒）','number',30,{'min':1,'max':600}),
'WORKBENCH_MEDIA_MAX_PIXELS':('图片像素上限','number',40000000,{'min':1}),
'WORKBENCH_MEDIA_MAX_PAGES':('文档页数上限','number',300,{'min':1}),
'WORKBENCH_MEDIA_MAX_TABLE_CELLS':('表格单元格上限','number',100000,{'min':1}),
'WORKBENCH_INGESTION_VISION':('启用图片理解','boolean',False,{}),
'WORKBENCH_OCR_LANGUAGE':('文字识别语言','string','eng',{}),
'WORKBENCH_OCR_COMMAND':('文字识别工具','string','tesseract',{}),
'WORKBENCH_OFFICE_COMMAND':('办公文档转换工具','string','libreoffice',{}),
'WORKBENCH_BUILD_MAX_MODEL_CALLS':('构建模型调用上限','number',0,{'min':0}),
'WORKBENCH_INGESTION_MAX_MODEL_CALLS':('资料理解调用上限','number',4,{'min':1}),
'WORKBENCH_SPECIALIZED':('专业知识组织','boolean',False,{}),
'WORKBENCH_INDEX_POLICY':('知识更新策略','select','full',{'options':['full','tiered','tiered_bounded']}),
'WORKBENCH_BUILD_PROFILE':('知识构建模式','select','reference_full',{'options':['reference_full','budgeted_index']}),
'WORKBENCH_BUILD_CACHE':('复用构建结果','boolean',False,{}),
'WORKBENCH_COMMUNITY_REPORTS':('生成主题报告','select','on',{'options':['on','off']}),
'WORKBENCH_HEAVY_RATIO':('深度处理比例','number',0.3,{'min':0.000001,'max':1}),
'WORKBENCH_HEAVY_TOKEN_BUDGET':('深度处理预算','number',0,{'min':0}),
'WORKBENCH_SELECTION_CANDIDATES':('候选数量','number',64,{'min':8,'max':256}),
'WORKBENCH_WRITE_BATCH_ROWS':('写入批次行数','number',256,{'min':1,'max':10000}),
'WORKBENCH_WRITE_BATCH_BYTES':('写入批次字节','number',2097152,{'min':1024,'max':67108864}),
'WORKBENCH_SPECIALIZED_PROTOCOL':('知识抽取协议','select','legacy_v1',{'options':['legacy_v1','compact_v2']}),
'WORKBENCH_SPECIALIZED_LOCAL_REPAIRS':('局部修复次数','number',0,{'min':0,'max':1}),
'WORKBENCH_COOKIE_SECURE':('仅通过安全连接发送登录凭据','boolean',False,{}),
'WORKBENCH_REQUEST_WINDOW_SECONDS':('访问频率窗口（秒）','number',60,{'min':1}),
'WORKBENCH_QUERY_WINDOW_REQUESTS':('窗口内提问上限','number',30,{'min':1}),
'WORKBENCH_USER_ACTIVE_SLOTS':('每人并行任务数','number',2,{'min':1}),
'WORKBENCH_GLOBAL_ACTIVE_SLOTS':('全局并行任务数','number',8,{'min':1}),
'WORKBENCH_LOGIN_WINDOW_REQUESTS':('窗口内登录次数','number',10,{'min':1}),
'WORKBENCH_ALLOWED_ORIGINS':('允许访问的网页来源','string','http://127.0.0.1:3010,http://localhost:3010,http://127.0.0.1:8020,http://localhost:8020',{}),
'WORKBENCH_QUERY_DEFAULTS_JSON':('回答默认偏好','json','{"schema_version":1,"retrieval":{},"agent":{}}',{}),
}
LABELS={'CUDA_VISIBLE_DEVICES':'可见计算设备（禁用 GPU）','OMP_NUM_THREADS':'CPU 计算线程数','OPENBLAS_NUM_THREADS':'矩阵计算线程数','TOKENIZERS_PARALLELISM':'分词并行','POSTGRES_PASSWORD':'数据库密码','NEO4J_PASSWORD':'图服务密码','WORKBENCH_DATABASE_URL':'数据库连接','WORKBENCH_REDIS_URL':'队列连接','WORKBENCH_NEO4J_URI':'图服务连接','WORKBENCH_NEO4J_USER':'图服务账号','WORKBENCH_ASSET_ROOT':'原件保存位置','WORKBENCH_INDEX_ROOT':'索引保存位置','WORKBENCH_CHECKPOINT_SCHEMA':'任务检查点空间','WORKBENCH_CHUNK_TOKENIZER_PATH':'资料分词器位置','WORKBENCH_ONTOLOGY_PATH':'知识类型文件','WORKBENCH_BOOTSTRAP_PASSWORD':'账号初始化密码','GRAPHRAG_WORKBENCH_OUTPUT':'索引输出位置','GRAPHRAG_WORKBENCH_ROOT':'工作目录','GRAPHRAG_WORKBENCH_STATIC':'前端资源位置','RAGAS_JUDGE_API_KEY':'评测模型密钥','RAGAS_JUDGE_BASE_URL':'评测模型地址','RAGAS_JUDGE_MODEL':'评测模型名称'}


def fields():
    inventory = json.loads(Path(__file__).with_name('inventory.json').read_text())
    inventory.append({'key':'WORKBENCH_QUERY_DEFAULTS_JSON','category':'回答偏好','sensitive':False})
    result=[]
    for row in inventory:
        key=row['key']; category=next(k for k,v in CATEGORIES.items() if v==row['category'])
        role=next((r for r in ROLE_LABELS if key.startswith('WORKBENCH_'+r.upper()+'_')),None)
        suffix=key[len('WORKBENCH_'+role.upper()+'_'):] if role else ''
        label,kind,default,constraints=PROVIDER_FIELDS[suffix] if role else OTHER_FIELDS.get(key,(LABELS.get(key,key),'string','',{}))
        irrelevant=bool(role and ((suffix in {'DIMENSIONS','SEND_DIMENSIONS','PRECISION','QUANTIZATION'} and role!='embedding') or (suffix in {'ENABLE_THINKING','JSON_MODE','TOKEN_PARAMETER','TEMPERATURE','MAX_OUTPUT_TOKENS'} and role in {'embedding','rerank'})))
        locked=category in {'deployment','evaluation'} or key.endswith(('_PATH','_COMMAND')) or irrelevant
        reason='由部署环境管理' if locked else None
        if irrelevant: reason='此模型角色不使用该参数'
        maintenance=category=='storage'
        sensitive=row.get('sensitive',False) or key.endswith(('_PASSWORD','_API_KEY')) or key in {'WORKBENCH_DATABASE_URL','WORKBENCH_REDIS_URL'}
        result.append({'key':key,'label':(ROLE_LABELS[role]+' · ' if role else '')+label,'category':category,'type':kind,'default':default,'sensitive':sensitive,'read_only':locked,'locked_reason':reason,'advanced':bool(role and suffix not in {'PROVIDER','BASE_URL','MODEL','API_KEY','DIMENSIONS'}) or category=='deployment','supported_role':role,'source_binding':'deploy/.env:'+key,'constraints':constraints,'dependencies':[], 'apply_policy':'maintenance' if maintenance else 'reload', 'impact':'需要维护计划，当前配置不会被修改' if maintenance else '保存后需受控重新加载；现有任务和资料版本不会自动更改'})
    return result
