import assert from 'node:assert/strict';
import { test } from 'node:test';
import { filterTasks, taskStatusLabel, TaskRequestScope } from '../lib/task-center.ts';

const task = (overrides = {}) => ({ id: 'a', kind: 'query', title: 'Question', status: 'running', stage: 'retrieving', created_at: '2026-11-13T08:00:00Z', finished_at: null, cancel_requested: false, can_cancel: true, result: null, error: null, links: {}, ...overrides });

test('cancellation remains pending until server reports a terminal status', () => {
  assert.equal(taskStatusLabel(task({cancel_requested:true})), '已请求停止 · 等待确认');
  assert.equal(taskStatusLabel(task({cancel_requested:true,status:'cancelled'})), '已取消');
  assert.equal(taskStatusLabel(task({cancel_requested:true,status:'succeeded'})), '已完成');
  assert.equal(taskStatusLabel(task({status:'interrupted'})), '已中断');
});
test('filters distinguish active work from failures and filter by task kind', () => {
  const rows = [task(), task({id:'b',kind:'ingestion',status:'failed'}), task({id:'c',kind:'ingestion',status:'queued'}), task({id:'d',status:'cancelled'})];
  assert.deepEqual(filterTasks(rows,'all','active').map(t=>t.id), ['a','c']);
  assert.deepEqual(filterTasks(rows,'ingestion','all').map(t=>t.id), ['b','c']);
  assert.deepEqual(filterTasks(rows,'all','failed').map(t=>t.id), ['b']);
});
test('request scope invalidates stale and unmounted requests, even if transport ignores abort', () => {
  const scope = new TaskRequestScope();
  const old = scope.next();
  const current = scope.next();
  assert.equal(old.signal.aborted,true);
  assert.equal(old.isCurrent(),false);
  assert.equal(current.isCurrent(),true);
  scope.cancel();
  assert.equal(current.signal.aborted,true);
  assert.equal(current.isCurrent(),false);
});

test('query answers and successful ingestion details remain readable without raw JSON', async () => {
  const { summarizeTaskResult } = await import('../lib/task-center.ts');
  assert.equal(summarizeTaskResult(task({result:{answer:'回答正文',citations:['E1']}})).answer,'回答正文');
  assert.deepEqual(summarizeTaskResult(task({kind:'ingestion',result:{kind:'ingest',document_version_id:'doc-1'}})).facts,[{label:'处理内容',value:'文档解析'},{label:'文档版本',value:'doc-1'}]);
});

test('revoked task access clears previous content while transient errors preserve the last snapshot', async () => {
  const { shouldClearTaskContent } = await import('../lib/task-center.ts');
  for (const status of [401,403,404,410]) assert.equal(shouldClearTaskContent(status),true);
  assert.equal(shouldClearTaskContent(503),false);
});
test('task center never displays evaluation or unknown tasks returned by the API', () => {
  const rows = [task(), task({id:'b',kind:'ingestion'}), task({id:'c',kind:'ragas'}), task({id:'d',kind:'unknown'})];
  assert.deepEqual(filterTasks(rows,'all','all').map(row => row.id), ['a','b']);
  assert.deepEqual(filterTasks(rows,'all','active').map(row => row.id), ['a','b']);
});
