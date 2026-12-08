"""Atomic, allowlisted dotenv administration with protected audit and CAS.

The file is the persisted truth. Native acknowledgements report each live
process's startup revision; this service never mutates os.environ.
"""
import fcntl
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shlex
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .schema import CATEGORIES, fields

DEFAULT_PATH = Path(__file__).resolve().parents[2] / 'deploy' / '.env'
ASSIGNMENT = re.compile(r'^\s*(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$')


class ConfigError(ValueError):
    def __init__(self, code, message='配置操作未完成', status=422):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


def _comment(value):
    quote=None;escaped=False
    for i,char in enumerate(value):
        if escaped: escaped=False;continue
        if char=='\\' and quote!="'":escaped=True;continue
        if char in {"'",'"'}:
            if quote==char:quote=None
            elif quote is None:quote=char
        if char=='#' and quote is None and i>0 and value[i-1].isspace():return value[:i].rstrip(),value[i:]
    return value.rstrip(),''


def parse_env(raw: str) -> dict[str,str]:
    """Accept data assignments, never evaluate shell expressions."""
    values={}
    for number,line in enumerate(raw.splitlines(),1):
        if not line.strip() or line.lstrip().startswith('#'): continue
        match=ASSIGNMENT.fullmatch(line)
        if not match or any(c in line for c in ('$', '`', '\x00')):
            raise ConfigError('invalid_file',f'第 {number} 行需要迁移为标准配置格式')
        key,value=match.groups()
        value,_=_comment(value)
        if value and value[0].isspace():raise ConfigError('invalid_file',f'第 {number} 行等号后不允许空格')
        if key in values: raise ConfigError('invalid_file',f'第 {number} 行存在重复字段')
        # Unquoted shell operators are forbidden. Quoted JSON remains data.
        try:
            lexer=shlex.shlex(value,posix=True,punctuation_chars=';&|<>()')
            lexer.whitespace_split=True; lexer.commenters=''
            parts=list(lexer)
        except ValueError:
            raise ConfigError('invalid_file',f'第 {number} 行引号格式无效') from None
        if len(parts)>1 or (parts and parts[0] in {';','&','|','<','>','(',')'}):
            raise ConfigError('invalid_file',f'第 {number} 行必须是单行数据值')
        values[key]=parts[0] if parts else ''
    return values


def render_env(raw, values):
    old=parse_env(raw); seen=set(); result=[]
    for line in raw.splitlines(keepends=True):
        match=ASSIGNMENT.fullmatch(line.rstrip('\r\n'))
        if not match:
            result.append(line); continue
        key=match.group(1); seen.add(key)
        if key not in values: continue
        if old[key]==values[key]: result.append(line)
        else:
            _,comment=_comment(match.group(2))
            result.append(key+'='+shlex.quote(values[key])+(' '+comment if comment else '')+'\n')
    additions=[key+'='+shlex.quote(value)+'\n' for key,value in values.items() if key not in seen]
    if additions and result and not result[-1].endswith('\n'): result.append('\n')
    rendered=''.join(result+additions)
    if parse_env(rendered)!=values: raise ConfigError('invalid_format','配置无法安全序列化')
    return rendered


def query_defaults(value=None):
    """Resolve startup-consumed query defaults without mutating global state."""
    from workbench.domain.contracts import AgentConfig, RetrievalConfig
    raw=os.environ.get('WORKBENCH_QUERY_DEFAULTS_JSON','') if value is None else value
    if not raw: return {'schema_version':1,'retrieval':{},'agent':{}}
    try:
        data=json.loads(raw)
        if not isinstance(data,dict) or set(data)-{'schema_version','retrieval','agent'} or data.get('schema_version')!=1: raise ValueError()
        for key,model in [('retrieval',RetrievalConfig),('agent',AgentConfig)]:
            if not isinstance(data.get(key,{}),dict): raise ValueError()
            declared=set(data.get(key,{}))
            data[key]=model.model_validate(data.get(key,{})).model_dump(include=declared)
        return data
    except (ValueError,TypeError):
        raise ConfigError('invalid_query_defaults','回答偏好不符合检索和智能回答参数约束') from None


def _atomic(path, content, mode=0o600, *, expected=None):
    path=Path(path)
    if path.is_symlink(): raise ConfigError('unsafe_path','配置文件不能是符号链接',409)
    original=path.stat() if path.exists() else None
    fd,name=tempfile.mkstemp(prefix='.'+path.name+'.',dir=path.parent)
    try:
        os.fchmod(fd,mode)
        if original:
            os.fchown(fd,original.st_uid,original.st_gid)
        with os.fdopen(fd,'wb') as out:
            out.write(content if isinstance(content,bytes) else content.encode()); out.flush(); os.fsync(out.fileno())
        if expected is not None:
            observed=path.read_bytes()
            if observed!=expected:
                error=ConfigError('conflict','配置文件在保存期间发生修改，请重新合并',409)
                error.observed=observed
                raise error
        os.replace(name,path)
        directory=os.open(path.parent,os.O_RDONLY)
        try: os.fsync(directory)
        finally: os.close(directory)
    finally:
        if os.path.exists(name): os.unlink(name)


class ConfigService:
    def __init__(self,path=DEFAULT_PATH, *, locked=None):
        self.path=Path(path)
        self.state_dir=self.path.parent / '.settings-state'
        self._fields={f['key']:f for f in fields()}
        # Overrides are explicit deployment policy, never inferred from inherited env.
        self.locked=dict(locked) if locked is not None else {key:os.environ[key] for key in os.environ.get('WORKBENCH_CONFIG_LOCKED_KEYS','').split(',') if key in self._fields and key in os.environ}

    def _prepare(self):
        if not self.path.parent.is_dir(): raise ConfigError('unavailable','配置目录尚未挂载',503)
        if self.state_dir.is_symlink() or self.path.is_symlink(): raise ConfigError('unsafe_path','配置路径不允许符号链接',409)
        self.state_dir.mkdir(mode=0o700,exist_ok=True)
        os.chmod(self.state_dir,0o700)

    @contextmanager
    def _lock(self):
        self._prepare()
        lock=self.state_dir/'lock'
        fd=os.open(lock,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX)
            yield
        finally: os.close(fd)

    def _json(self,name,default):
        path=self.state_dir/name
        if path.is_symlink(): raise ConfigError('unsafe_path','配置元数据路径无效',409)
        return json.loads(path.read_text()) if path.exists() else default

    def _write_json(self,name,value):
        _atomic(self.state_dir/name,json.dumps(value,ensure_ascii=False,sort_keys=True)+'\n')

    def _state(self):
        state=self._json('state.json',None)
        if state is None:
            state={'salt':secrets.token_hex(32),'history':[],'requests':{},'current':None,'pending':None}
            self._write_json('state.json',state)
        return state

    def _revision(self,raw,state):
        return hmac.new(bytes.fromhex(state['salt']),raw.encode(),hashlib.sha256).hexdigest()

    def is_admin(self,user_id):
        # Read access never creates directories or touches the actual dotenv.
        try: return user_id in self._json('admins.json',[])
        except (OSError,ValueError): return False

    def grant_admin(self,user_id):
        with self._lock():
            admins=self._json('admins.json',[])
            if user_id not in admins: admins.append(user_id)
            self._write_json('admins.json',admins)

    def allow_host(self,host):
        if not re.fullmatch(r'[A-Za-z0-9.:-]+',host): raise ConfigError('invalid_host','主机名称无效')
        with self._lock():
            hosts=self._json('model-hosts.json',[])
            if host not in hosts: hosts.append(host)
            self._write_json('model-hosts.json',hosts)

    def schema(self):
        values=[]
        for field in self._fields.values():
            item=dict(field)
            if field['key'] in self.locked: item.update(read_only=True,locked_reason='由部署声明覆盖')
            values.append(item)
        return {'schema_version':1,'categories':[{'id':k,'label':v} for k,v in CATEGORIES.items()],'fields':values}

    def _read(self):
        if self.path.is_symlink(): raise ConfigError('unsafe_path','配置路径无效',409)
        try: return self.path.read_bytes().decode('utf-8')
        except UnicodeError: raise ConfigError('invalid_file','配置文件必须为 UTF-8 单行数据格式') from None
        except OSError: raise ConfigError('unavailable','配置文件不可读取，请检查部署挂载',503) from None

    def _display(self,key,value):
        field=self._fields[key]
        if field['sensitive']: return {'is_set':bool(value)}
        if value is None: return field['default']
        try:
            if field['type']=='boolean': return value.lower()=='true'
            if field['type']=='number':
                numeric=float(value)
                return int(numeric) if numeric.is_integer() else numeric
        except (ValueError,OverflowError): pass
        return value

    def _diff(self,old,new):
        return [{'key':key,'label':field['label'],'sensitive':field['sensitive'],'before':self._display(key,old.get(key)),'after':self._display(key,new.get(key))} for key,field in self._fields.items() if old.get(key)!=new.get(key)]

    def _observe(self,raw,state,source='file',actor='文件修改'):
        self._check_file(parse_env(raw))
        revision=self._revision(raw,state)
        if state['pending']:
            pending=state['pending']
            if revision==pending['revision']:
                state['history'].insert(0,pending['record']);state['current']=revision
                if pending.get('request_key'):state['requests'][pending['request_key']]=pending['request']
            state['pending']=None
            self._write_json('state.json',state)
        if revision!=state['current']:
            old={}
            if state['current']:
                old=parse_env((self.state_dir/(state['current']+'.env')).read_text())
            _atomic(self.state_dir/(revision+'.env'),raw)
            record={'id':revision,'revision':revision,'previous_revision':state['current'],'created_at':datetime.now(timezone.utc).isoformat(),'actor':actor,'source':source,'status':'pending_reload','changes':self._diff(old,parse_env(raw))}
            state['history'].insert(0,record); state['current']=revision
            self._write_json('state.json',state)
        return revision

    def _snapshot(self,raw,state):
        values=parse_env(raw)
        self._check_file(values)
        revision=self._observe(raw,state)
        public={};secret={};sources={}
        for key,field in self._fields.items():
            value=self.locked.get(key,values.get(key))
            if field['sensitive']: secret[key]={'is_set':bool(value),'revision':self._revision(key+'='+str(value or ''),state)}
            else: public[key]=self._display(key,value)
            if key not in values and key not in self.locked and values.get('WORKBENCH_BUILD_PROFILE')=='budgeted_index':
                if key=='WORKBENCH_BUILD_CACHE':public[key]=True
                if key=='WORKBENCH_COMMUNITY_REPORTS':public[key]='off'
                if key=='WORKBENCH_INDEX_POLICY':public[key]='tiered_bounded'
            sources[key]={'effective_source':'deployment' if key in self.locked else 'file' if key in values else 'default','locked_reason':'由部署声明覆盖' if key in self.locked else field['locked_reason']}
        from .runtime import application_status
        from .model_setup import model_setup
        return {'base_revision':revision, 'persisted_revision':revision, 'values':public,
                'model_setup':model_setup({**values, **self.locked}),
                'secrets':secret, 'field_sources':sources, 'sync_status':'synced', 'errors':[],
                'capabilities':{'probe':False, 'apply':False, 'controlled_cli':True},
                'file_label':'deploy/.env',
                'extraction_inherited':not any(k.startswith('WORKBENCH_EXTRACTION_') and v.strip() for k,v in values.items()),
                **application_status(self, revision)}

    def snapshot(self):
        try:
            with self._lock(): return self._snapshot(self._read(),self._state())
        except ConfigError as exc:
            return {'base_revision':None,'persisted_revision':None,'effective_revision':None,'values':{},'secrets':{},'field_sources':{},'sync_status':'invalid_file' if exc.code=='invalid_file' else 'unavailable','apply_status':'pending_reload','services':[],'errors':[{'key':'','message':exc.message}],'capabilities':{'probe':False,'apply':False},'file_label':'deploy/.env'}
        except OSError:
            return {'base_revision':None,'persisted_revision':None,'effective_revision':None,'values':{},'secrets':{},'field_sources':{},'sync_status':'read_only','apply_status':'pending_reload','services':[],'errors':[{'key':'','message':'配置目录不可写，无法保存版本记录'}],'capabilities':{'probe':False,'apply':False},'file_label':'deploy/.env'}

    def startup_snapshot(self, expected=None):
        """Read content and its identity together; callers keep this snapshot immutable."""
        with self._lock():
            raw = self._read()
            values = parse_env(raw)
            # Startup must remain usable while optional model groups are incomplete.
            # Explicit activation requires a fully valid saved file.
            if expected is not None:
                self._check_file(values)
            revision = self._revision(raw, self._state())
            if expected is not None and expected != revision:
                raise ConfigError('conflict', '保存版本已变化，请刷新配置后重新应用', 409)
            return values, revision

    def apply_plan(self, revision):
        _, revision = self.startup_snapshot(revision)
        return {'mode':'controlled_cli', 'applied':False, 'revision':revision,
                'command':f'bash scripts/workbench.sh apply-config --revision {revision}',
                'message':'在本项目终端执行：等待当前任务结束后重启服务，并核对全部服务版本。命令失败时查看各服务状态和日志。'}

    def _candidate(self,body,old,validate_all=False):
        values=dict(old);errors=[]; patch=body.get('patch',{});secret=body.get('secrets',{})
        if not isinstance(patch,dict) or not isinstance(secret,dict): raise ConfigError('invalid_patch','配置修改格式无效')
        for key,value in patch.items():
            f=self._fields.get(key)
            if not f: errors.append({'key':key,'message':'不支持此配置项'});continue
            if f['read_only'] or key in self.locked: errors.append({'key':key,'message':'此配置由部署环境管理'});continue
            if f['sensitive']: errors.append({'key':key,'message':'密钥须使用保留、更换或清除操作'});continue
            if value is None: values.pop(key,None);continue
            if not isinstance(value,(str,int,float,bool)): errors.append({'key':key,'message':'配置必须是单个数据值'});continue
            values[key]=str(value).lower() if isinstance(value,bool) else str(value)
        for key,intent in secret.items():
            f=self._fields.get(key)
            if not f or not f['sensitive'] or f['read_only'] or key in self.locked:
                errors.append({'key':key,'message':'密钥字段不可修改'});continue
            if not isinstance(intent,dict): errors.append({'key':key,'message':'密钥操作无效'});continue
            action=intent.get('intent')
            if action=='keep': continue
            if action=='clear': values.pop(key,None)
            elif action=='replace' and isinstance(intent.get('value'),str) and intent['value']:
                values[key]=intent['value']
            else: errors.append({'key':key,'message':'请选择保留、更换或清除密钥'})
        if body.get('inherit_extraction'):
            for key in list(values):
                if key.startswith('WORKBENCH_EXTRACTION_'):
                    if key in self.locked: errors.append({'key':key,'message':'资料理解角色被部署覆盖，不能切换继承'})
                    else: values.pop(key)
        changed={k for k in set(old)|set(values) if old.get(k)!=values.get(k)}
        if validate_all: changed|=set(values)&set(self._fields)
        for key in changed:
            if key not in self._fields or key not in values:continue
            f=self._fields[key];value=values[key];constraints=f['constraints']
            if validate_all and (f['read_only'] or (key.startswith('WORKBENCH_EXTRACTION_') and value=='') or (key=='WORKBENCH_EMBEDDING_DIMENSIONS' and value=='0' and not values.get('WORKBENCH_EMBEDDING_MODEL'))):continue
            try:
                if any(c in value for c in ('\n','\r','\x00','$','`')):raise ValueError('只允许安全的单行值')
                if len(value)>32768:raise ValueError('配置值过长')
                if f['type']=='number':
                    n=float(value)
                    if not math.isfinite(n) or n<constraints.get('min',-math.inf) or n>constraints.get('max',math.inf):raise ValueError('数值超出允许范围')
                    if key not in {'WORKBENCH_HEAVY_RATIO','WORKBENCH_MEDIA_RENDER_SCALE'} and not key.endswith('_TIMEOUT') and not n.is_integer():raise ValueError('此字段必须为整数')
                if f['type']=='boolean' and value not in {'true','false'}:raise ValueError('必须选择是或否')
                if constraints.get('options') and value not in constraints['options']:raise ValueError('请选择有效选项')
                if key.endswith('_TEMPERATURE') and value!='omit' and not 0<=float(value)<=2:raise ValueError('温度应为 0–2 或 omit')
                if key.endswith('_BASE_URL') and value:
                    u=urlsplit(value);u.port
                    allowed={'localhost','127.0.0.1','::1','host.docker.internal'}|set(self._json('model-hosts.json',[]))
                    previous=urlsplit(old.get(key,''))
                    if previous.hostname:allowed.add(previous.hostname)
                    if u.scheme not in {'http','https'} or not u.hostname or u.username or u.password or u.query or u.fragment or u.hostname not in allowed or any(c.isspace() for c in value):raise ValueError('地址须为部署允许的模型主机，不能含凭据或查询参数')
                    if u.path.endswith(('/chat/completions','/embeddings','/rerank','/api')):raise ValueError('请填写兼容 API 的基础地址')
                if key=='WORKBENCH_QUERY_DEFAULTS_JSON':query_defaults(value)
                if key=='WORKBENCH_REQUEST_POLICY_JSON':
                    from workbench.domain.budgets import parse_policy
                    parse_policy(value)
            except (ValueError,TypeError,OverflowError):errors.append({'key':key,'message':'字段值不符合类型、范围或部署允许规则'})
        # Validate dependencies only for affected groups, permitting incomplete roles in setup.
        merged={k:self._display(k,values.get(k)) for k in self._fields if not self._fields[k]['sensitive']}
        for suffix,minimum in [('TOKENS',64),('BYTES',256)]:
            child='WORKBENCH_CHUNK_CHILD_'+suffix;parent='WORKBENCH_CHUNK_PARENT_'+suffix
            if changed&{child,parent}:
                try:
                    if not minimum<=int(merged[child])<=int(merged[parent]):raise ValueError()
                except (TypeError,ValueError): errors.append({'key':child,'message':'子段落不能大于父段落，且不能小于最小值'})
        if any(self._fields.get(k,{}).get('category')=='knowledge' for k in changed):
            from workbench.ingestion.build_options import options
            from workbench.ingestion.specialized import configuration
            try:
                options(values)
                configuration(values,validate_only=True)
            except (ValueError,TypeError):
                errors.append({'key':'WORKBENCH_BUILD_PROFILE','message':'知识构建参数不符合运行约束，请核对构建模式、抽取协议、预算和更新策略'})
        for role in ['CHAT','EXTRACTION','EMBEDDING','RERANK','VISION']:
            prefix='WORKBENCH_'+role+'_'
            if not any(k.startswith(prefix) for k in changed):continue
            from workbench.models.providers import ProviderConfig, ModelError
            try:
                provider=ProviderConfig.from_env(role.lower(),values)
                if values.get(prefix+'MODEL') or values.get(prefix+'BASE_URL'):
                    provider.validate()
                if provider.batch_tokens and not provider.tokenizer_path:
                    raise ModelError('batch_tokens_require_tokenizer')
                if role=='RERANK' and provider.provider=='ollama':
                    raise ModelError('ollama_rerank_unsupported')
            except (ValueError,TypeError,ModelError):
                errors.append({'key':prefix+'MODEL','message':'此模型组不符合服务类型、地址、模型名称或参数约束'})
        return values,errors

    def _check_file(self,values):
        _,errors=self._candidate({},values,validate_all=True)
        if errors:raise ConfigError('invalid_file','配置文件字段不符合约束：'+ '、'.join(dict.fromkeys(self._fields.get(e['key'],{}).get('label','配置') for e in errors)))

    def _validate(self,body,raw,state):
        old=parse_env(raw);revision=self._observe(raw,state)
        candidate,errors=self._candidate(body,old,validate_all=True)
        if body.get('base_revision')!=revision:errors.append({'key':'','message':'配置文件已更新，请先合并最新修改'})
        diff=self._diff(old,candidate)
        maintenance=any(self._fields[row['key']]['apply_policy']=='maintenance' for row in diff)
        return {'valid':not errors,'errors':errors,'diff':diff,'impact':list(dict.fromkeys(self._fields[row['key']]['impact'] for row in diff)),'maintenance_required':maintenance,'base_revision':revision},candidate

    def validate(self,body):
        with self._lock():return self._validate(body,self._read(),self._state())[0]

    def save(self,body,actor):
        request_id=body.get('request_id','')
        if not isinstance(request_id,str) or not 8<=len(request_id)<=100:raise ConfigError('invalid_request_id','保存需要有效的请求编号')
        with self._lock():
            state=self._state();raw=self._read();parse_env(raw)
            request_key=str(actor)+':'+request_id
            digest=self._revision(json.dumps(body,sort_keys=True),state)
            previous=state['requests'].get(request_key)
            if previous:
                if previous['digest']!=digest:raise ConfigError('idempotency_conflict','请求编号已用于其他修改',409)
                return self._snapshot(raw,state)
            current=self._observe(raw,state)
            if body.get('base_revision')!=current:raise ConfigError('conflict','配置文件已更新，请合并后保存',409)
            validation,values=self._validate(body,raw,state)
            if not validation['valid']:raise ConfigError('validation_failed','配置校验失败，请先校验草稿')
            if validation['maintenance_required']:raise ConfigError('maintenance_required','此修改需要维护计划；当前配置未变，请拆分普通字段与维护字段',409)
            if not validation['diff']:return self._snapshot(raw,state)
            rendered=render_env(raw,values);revision=self._revision(rendered,state)
            record={'id':revision,'revision':revision,'previous_revision':current,'created_at':datetime.now(timezone.utc).isoformat(),'actor':actor,'source':'web','status':'pending_reload','changes':validation['diff']}
            _atomic(self.state_dir/(revision+'.env'),rendered)
            pending={'revision':revision,'record':record,'request_key':request_key,'request':{'digest':digest,'revision':revision}}
            state['pending']=pending;self._write_json('state.json',state)
            # A direct editor does not share this lock. Check drift immediately before replace.
            if self._read()!=raw:
                state['pending']=None;self._write_json('state.json',state)
                raise ConfigError('conflict','配置文件在保存期间发生修改，请重新合并',409)
            try:
                _atomic(self.path,rendered,expected=raw.encode())
            except ConfigError as exc:
                if hasattr(exc,'observed'):
                    drift=hmac.new(bytes.fromhex(state['salt']),exc.observed,hashlib.sha256).hexdigest()
                    _atomic(self.state_dir/('drift-'+drift+'.env'),exc.observed)
                state['pending']=None;self._write_json('state.json',state)
                raise
            # If an external editor wins after replace, never claim our version is effective.
            after=self._read()
            if after!=rendered:
                _atomic(self.state_dir/('drift-'+self._revision(after,state)+'.env'),after)
                raise ConfigError('conflict','保存后检测到外部修改，请重新读取并合并',409)
            self._observe(rendered,state)
            return self._snapshot(rendered,state)

    def history(self,offset=0,limit=30):
        with self._lock():
            state=self._state()
            try:self._observe(self._read(),state)
            except ConfigError:pass
            return {'items':state['history'][offset:offset+limit],'total':len(state['history'])}

    def restore(self,revision):
        if not re.fullmatch(r'[a-f0-9]{64}',revision):raise ConfigError('not_found','配置版本不存在',404)
        with self._lock():
            state=self._state();raw=self._read();base=self._observe(raw,state)
            if not any(r['revision']==revision for r in state['history']):raise ConfigError('not_found','配置版本不存在',404)
            old=parse_env((self.state_dir/(revision+'.env')).read_text());current=parse_env(raw)
            patch={k:(self._display(k,old[k]) if k in old else None) for k,f in self._fields.items() if not f['sensitive'] and not f['read_only'] and old.get(k)!=current.get(k)}
            return {'base_revision':base,'patch':patch,'secrets':{},'warnings':['密钥不包含在恢复草稿中；如需恢复，请在服务端维护流程中处理。']}
