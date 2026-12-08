import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as journey from '../lib/run-presentation.ts';
import * as taskCenter from '../lib/task-center.ts';

const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
test('navigating away during run restoration never reconnects the previous stream', async () => {
  assert.equal(typeof journey.followRestoredRun, 'function');
  const response = deferred(); let current = true; const followed = [];
  const restore = journey.followRestoredRun('old-run', () => response.promise, () => current, id => followed.push(id));
  current = false; response.resolve({status:'running'}); await restore;
  assert.deepEqual(followed, []);
});
test('returning to an active run follows it while completed runs remain readable without streaming', async () => {
  assert.equal(typeof journey.followRestoredRun, 'function');
  const followed = [];
  await journey.followRestoredRun('active', async () => ({status:'queued'}), () => true, id => followed.push(id));
  await journey.followRestoredRun('complete', async () => ({status:'answered'}), () => true, id => followed.push(id));
  assert.deepEqual(followed, ['active']);
});
test('stale restoration before a request begins does not load an old run', async () => {
  assert.equal(typeof journey.followRestoredRun, 'function');
  let loaded = false;
  await journey.followRestoredRun('old', async () => { loaded = true; return {status:'running'}; }, () => false, () => assert.fail('stale stream'));
  assert.equal(loaded, false);
});
test('onboarding distinguishes missing models, an offline query worker, and parsed unpublished documents', () => {
  assert.equal(typeof journey.chatPrerequisites, 'function');
  const runtime = {models:{chat:{configured:false}},worker_status:'not_observed',workers:[]};
  const notices = journey.chatPrerequisites({runtime,kb:'kb-one',indexes:{active_revision:null,items:[]},hasLibraries:true});
  assert.deepEqual(notices.map(row=>row.kind), ['model','worker','publication']);
  assert.equal(notices[0].destination.view,'settings');
  assert.equal(notices[1].destination.view,'diagnostics');
  assert.deepEqual(notices[2].destination,{view:'libraries',library:'kb-one'});
  assert.match(notices[2].message,/解析.*发布/);
});
test('configuration is not mistaken for verified model connectivity and other queues do not imply query capacity', () => {
  assert.equal(typeof journey.chatPrerequisites, 'function');
  const runtime = {models:{chat:{configured:true,probed:'not_run'}},worker_status:'recorded_fresh',workers:[{name:'worker:ingestion',fresh:true}],queues:{query:{status:'not_observed'}}};
  const notices=journey.chatPrerequisites({runtime,kb:'kb',indexes:{active_revision:'rev',items:[]},hasLibraries:true});
  assert.deepEqual(notices.map(row=>row.kind),['worker']);
  assert.deepEqual(journey.chatPrerequisites({runtime:{...runtime,queues:{query:{status:'recorded_fresh'}}},kb:'kb',indexes:{active_revision:'rev',items:[]},hasLibraries:true}),[]);
});
test('retry guidance navigates to the existing authorized workflow without replaying a task', () => {
  assert.equal(typeof taskCenter.taskRetryDestination,'function');
  assert.deepEqual(taskCenter.taskRetryDestination({kind:'ingestion',status:'failed',links:{kb_id:'kb/a'}}),{view:'libraries',library:'kb/a'});
  assert.deepEqual(taskCenter.taskRetryDestination({kind:'query',status:'tool_error',links:{conversation_id:'chat/a'}}),{view:'chat',conversation:'chat/a'});
  assert.equal(taskCenter.taskRetryDestination({kind:'query',status:'running',links:{conversation_id:'chat'}}),null);
  assert.equal(taskCenter.taskRetryDestination({kind:'ingestion',status:'cancelled',links:{}}),null);
});

test('a run POST completing after navigation cannot replace the current conversation URL', async () => {
  const scope = new taskCenter.TaskRequestScope();
  assert.equal(typeof scope.capture,'function');
  const view = scope.capture(), response = deferred(); let conversation = 'new-view';
  const submission = response.promise.then(id => { if(view.isCurrent())conversation=id; });
  scope.next(); response.resolve('previous-chat'); await submission;
  assert.equal(conversation,'new-view');
  assert.equal(scope.capture().isCurrent(),true);
});

test('text-only keyword questions do not require embedding, but hybrid questions explain missing retrieval setup', () => {
  const runtime={models:{chat:{configured:true},embedding:{configured:false}},worker_status:'recorded_fresh'};
  const input={runtime,kb:'kb',indexes:{active_revision:'revision',items:[]},hasLibraries:true};
  const hybrid=journey.chatPrerequisites({...input,mode:'hybrid'});
  assert.equal(hybrid[0]?.kind,'model');
  assert.match(hybrid[0]?.message??'',/向量检索/);
  assert.deepEqual(journey.chatPrerequisites({...input,mode:'bm25'}),[]);
});
test('a cancellation response after leaving tasks cannot overwrite the newly opened view', async () => {
  const scope = new taskCenter.TaskRequestScope(), response = deferred();
  const request = scope.next(); let currentDetail = {id:'new-task',status:'running'};
  const cancellation = response.promise.then(detail => { if(request.isCurrent())currentDetail=detail; });
  scope.cancel(); response.resolve({id:'old-task',status:'running',cancel_requested:true}); await cancellation;
  assert.deepEqual(currentDetail,{id:'new-task',status:'running'});
  assert.equal(taskCenter.taskStatusLabel({status:'running',cancel_requested:true}),'已请求停止 · 等待确认');
});

test('an accepted run keeps streaming if its immediate status read has a transient failure', async () => {
  const followed=[];
  await journey.followRestoredRun('accepted',async()=>undefined,()=>true,id=>followed.push(id),{status:'queued'});
  assert.deepEqual(followed,['accepted']);
});
test('accepted fallback never follows a stale view, a permanent read failure, or a completed run', async () => {
  const followed=[],response=deferred();let current=true;
  const restore=journey.followRestoredRun('stale',()=>response.promise,()=>current,id=>followed.push(id),{status:'queued'});
  current=false;response.resolve(undefined);await restore;
  await journey.followRestoredRun('missing',async()=>null,()=>true,id=>followed.push(id),{status:'queued'});
  await journey.followRestoredRun('done',async()=>({status:'answered'}),()=>true,id=>followed.push(id),{status:'queued'});
  await journey.followRestoredRun('unknown',async()=>undefined,()=>true,id=>followed.push(id));
  assert.deepEqual(followed,[]);
});
test('a just accepted run retains its submitted question and locks the view before a status read succeeds', () => {
  assert.equal(typeof journey.acceptedRunSnapshot,'function');
  const submitted={question:'Which valve?',config:{mode:'bm25',profile:'fast'}};
  const run=journey.acceptedRunSnapshot('run-accepted','chat-accepted',submitted);
  assert.equal(run.id,'run-accepted');
  assert.equal(run.conversation_id,'chat-accepted');
  assert.equal(run.question,'Which valve?');
  assert.equal(run.status,'queued');
  assert.equal(run.config.retrieval.mode,'bm25');
  assert.equal(run.answer,null);
  assert.deepEqual(run.citations,[]);
});

test('a late running response cannot replace the completed answer after the stream closes', async () => {
  assert.equal(typeof journey.readRunStatus,'function');
  const scope=new taskCenter.TaskRequestScope(),oldRead=deferred(),finalRead=deferred();
  let visible={id:'run',status:'running',answer:null},streamClosed=0;
  const accept=run=>{visible=run;if(run.status==='answered')streamClosed++;};
  const first=journey.readRunStatus(scope,()=>oldRead.promise,()=>true,accept);
  const final=journey.readRunStatus(scope,()=>finalRead.promise,()=>true,accept);
  finalRead.resolve({id:'run',status:'answered',answer:'Final answer'});await final;
  oldRead.resolve({id:'run',status:'running',answer:null});await first;
  assert.equal(visible.status,'answered');
  assert.equal(visible.answer,'Final answer');
  assert.equal(streamClosed,1);
});
test('an obsolete status-read rejection cannot display an error after a newer successful read', async () => {
  assert.equal(typeof journey.readRunStatus,'function');
  const scope=new taskCenter.TaskRequestScope();let rejectOld;
  const old=new Promise((_,reject)=>{rejectOld=reject;});const accepted=[];
  const first=journey.readRunStatus(scope,()=>old,()=>true,run=>accepted.push(run.status));
  await journey.readRunStatus(scope,async()=>({status:'answered'}),()=>true,run=>accepted.push(run.status));
  rejectOld(new Error('stale network failure'));await first;
  assert.deepEqual(accepted,['answered']);
});

test('runtime missing-credential status explains the API Key requirement without claiming verification',()=>{
  const runtime={models:{chat:{configured:false,status:'chat_missing_credentials'}},worker_status:'recorded_fresh'};
  const notices=journey.chatPrerequisites({runtime,kb:'kb',indexes:{active_revision:'rev',items:[]},hasLibraries:true,mode:'bm25'});
  assert.match(notices[0].message,/缺少 API Key/);
  assert.equal(notices[0].destination.view,'settings');
});
