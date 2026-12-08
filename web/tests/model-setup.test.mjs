import assert from 'node:assert/strict';
import {test} from 'node:test';
import * as settings from '../lib/settings-draft.ts';
const values={WORKBENCH_CHAT_MODEL:'configured-chat',WORKBENCH_CHAT_BASE_URL:'https://api.siliconflow.cn/v1',WORKBENCH_EMBEDDING_MODEL:'configured-vector',WORKBENCH_EMBEDDING_BASE_URL:'https://api.siliconflow.cn/v1',WORKBENCH_VISION_MODEL:'private-vision',WORKBENCH_VISION_BASE_URL:'https://other.example/v1'};
const fields=['CHAT','EXTRACTION','EMBEDDING','RERANK','VISION'].map(role=>({key:`WORKBENCH_${role}_API_KEY`,label:role,category:'models',sensitive:true}));
test('setup reflects the actual draft and inherited chat credentials without inventing defaults',()=>{
  assert.equal(typeof settings.modelSetupRows,'function');
  const rows=settings.modelSetupRows(values,{}, {},true,values);
  assert.equal(rows.find(row=>row.role==='chat').model,'configured-chat');
  assert.equal(rows.find(row=>row.role==='chat').status,'missing_credentials');
  assert.equal(rows.find(row=>row.role==='extraction').inherited,true);
  assert.equal(rows.find(row=>row.role==='extraction').model,'configured-chat');
  assert.equal(rows.find(row=>row.role==='rerank').status,'missing_configuration');
  const staged=settings.modelSetupRows({...values,WORKBENCH_CHAT_MODEL:'draft-chat'},{},{WORKBENCH_CHAT_API_KEY:{intent:'replace',value:'secret'}},true,values);
  assert.equal(staged[0].model,'draft-chat');assert.equal(staged[0].staged,true);assert.equal(staged[0].credential,'staged');
  assert.equal(staged[1].credential,'staged');assert.equal(staged[1].status,'ready_unverified');
  assert.equal(JSON.stringify(staged).includes('secret'),false);
});
test('saved credentials remain unverified and explicit clear wins over saved state',()=>{
  assert.equal(typeof settings.modelSetupRows,'function');
  const saved={WORKBENCH_CHAT_API_KEY:{is_set:true}};
  assert.equal(settings.modelSetupRows(values,saved,{},true,values)[0].status,'ready_unverified');
  const cleared=settings.modelSetupRows(values,saved,{WORKBENCH_CHAT_API_KEY:{intent:'clear'}},true,values)[0];
  assert.equal(cleared.status,'missing_credentials');assert.equal(cleared.credential,'clearing');
});
test('shared key staging excludes inherited extraction, other hosts, locked and missing fields',()=>{
  assert.equal(typeof settings.stageSiliconFlowKey,'function');
  const locked=fields.map(field=>field.key==='WORKBENCH_EMBEDDING_API_KEY'?{...field,locked_reason:'managed'}:field);
  const prior={WORKBENCH_VISION_API_KEY:{intent:'replace',value:'other-secret'}};
  const result=settings.stageSiliconFlowKey(values,locked,prior,true,' shared-key ');
  assert.deepEqual(result,{...prior,WORKBENCH_CHAT_API_KEY:{intent:'replace',value:'shared-key'}});
  assert.deepEqual(settings.stageSiliconFlowKey({...values,WORKBENCH_CHAT_BASE_URL:'https://api.siliconflow.cn.evil.test/v1'},locked,prior,true,'key'),prior);
  assert.deepEqual(settings.stageSiliconFlowKey(values,[],prior,true,'key'),prior);
  assert.deepEqual(settings.stageSiliconFlowKey(values,fields,prior,true,' '),prior);
});
test('independent extraction stages only when explicitly configured at the matching host',()=>{
  assert.equal(typeof settings.stageSiliconFlowKey,'function');
  const result=settings.stageSiliconFlowKey({...values,WORKBENCH_EXTRACTION_MODEL:'extract',WORKBENCH_EXTRACTION_BASE_URL:'https://api.siliconflow.cn/v1'},fields,{},false,'key');
  assert.equal(result.WORKBENCH_EXTRACTION_API_KEY.value,'key');
  assert.equal(result.WORKBENCH_VISION_API_KEY,undefined);
});

test('shared credentials never stage to insecure URLs, URL userinfo, or read-only keys',()=>{
  for(const url of ['http://api.siliconflow.cn/v1','https://user:pass@api.siliconflow.cn/v1','not-a-url']) {
    const result=settings.stageSiliconFlowKey({...values,WORKBENCH_CHAT_BASE_URL:url},fields,{},true,'key');
    assert.equal(result.WORKBENCH_CHAT_API_KEY,undefined);
  }
  assert.equal(settings.stageSiliconFlowKey(values,fields.map(field=>({...field,read_only:true})),{},true,'key').WORKBENCH_CHAT_API_KEY,undefined);
});

test('keyless local provider defaults are configured while both SiliconFlow hosts need credentials',()=>{
  for(const [provider,baseUrl] of [['ollama','http://127.0.0.1:11434/v1'],['vllm','http://127.0.0.1:8000/v1']]) {
    const draft={WORKBENCH_CHAT_PROVIDER:provider,WORKBENCH_CHAT_MODEL:'local-model',WORKBENCH_CHAT_BASE_URL:''};
    const row=settings.modelSetupRows(draft,{}, {},false,draft)[0];
    assert.equal(row.baseUrl,baseUrl);assert.equal(row.status,'ready_unverified');
  }
  for(const baseUrl of ['https://api.siliconflow.cn/v1','https://api.siliconflow.com/v1']) {
    const draft={...values,WORKBENCH_CHAT_BASE_URL:baseUrl};
    assert.equal(settings.modelSetupRows(draft,{}, {},false,draft)[0].status,'missing_credentials');
  }
});
