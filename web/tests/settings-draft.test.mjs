import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mergeSettingsDraft, settingsPatch, matchesSetting, settingsApplyLabel, updateQueryDefaults, readQueryDefaults } from '../lib/settings-draft.ts';

const fields = [{key:'MODEL',label:'回答模型',category:'models'}, {key:'TIMEOUT',label:'响应等待时间',category:'models'}, {key:'KEY',label:'密钥',category:'models',sensitive:true}];

test('external updates merge untouched fields and retain non-overlapping local edits', () => {
  const result = mergeSettingsDraft({MODEL:'a',TIMEOUT:'30'}, {MODEL:'b',TIMEOUT:'30'}, {MODEL:'a',TIMEOUT:'60'}, {}, fields);
  assert.deepEqual(result.values, {MODEL:'b',TIMEOUT:'60'});
  assert.deepEqual(result.conflicts, []);
});

test('overlapping edits require a choice while equal changes do not', () => {
  const result = mergeSettingsDraft({MODEL:'a',TIMEOUT:'30'}, {MODEL:'b',TIMEOUT:'60'}, {MODEL:'c',TIMEOUT:'60'}, {}, fields);
  assert.deepEqual(result.conflicts, ['MODEL']);
  assert.equal(result.values.MODEL, 'b');
});

test('local secret intent is explicitly re-confirmed after external revision change', () => {
  const result = mergeSettingsDraft({MODEL:'a'}, {MODEL:'a'}, {MODEL:'b'}, {KEY:{intent:'replace',value:'private'}}, fields);
  assert.deepEqual(result.conflicts, ['KEY']);
  assert.equal(JSON.stringify(result.values).includes('private'), false);
});

test('patch omits unchanged and locked fields and never serializes masked secrets', () => {
  const result = settingsPatch({MODEL:'a',TIMEOUT:'30'}, {MODEL:'b',TIMEOUT:'30',KEY:'••••'}, {KEY:{intent:'keep'}}, [...fields,{key:'LOCK',label:'锁定',category:'models',read_only:true}]);
  assert.deepEqual(result, {patch:{MODEL:'b'},secrets:{}});
  assert.deepEqual(settingsPatch({}, {}, {KEY:{intent:'clear'}}, fields).secrets, {KEY:{intent:'clear'}});
});

test('search finds Chinese labels and advanced keys; saved is never called applied', () => {
  assert.equal(matchesSetting(fields[1], '响应'), true);
  assert.equal(matchesSetting(fields[1], 'timeout'), true);
  assert.equal(settingsApplyLabel('pending_reload'), '已保存，需重新加载');
  assert.notEqual(settingsApplyLabel('unknown'), '已应用');
});


test('friendly answer controls preserve unrelated retrieval and agent contracts', () => {
  const original = JSON.stringify({schema_version:1,retrieval:{max_rounds:3,profile:'deep'},agent:{max_search_rounds:4}});
  const updated = updateQueryDefaults(original, {profile:'fast',graph:true});
  assert.deepEqual(JSON.parse(updated), {schema_version:1,retrieval:{max_rounds:2,profile:'fast',graph:true,graph_strategy:'og_domain',selection_strategy:'task_path_coverage'},agent:{max_search_rounds:4}});
  assert.equal(readQueryDefaults('invalid'), null);
  assert.throws(() => updateQueryDefaults('invalid', {profile:'fast'}));
});

test('pending extraction inheritance detects external role changes including masked secrets', async () => {
  const { extractionInheritanceChanged } = await import('../lib/settings-draft.ts');
  assert.equal(typeof extractionInheritanceChanged, 'function');
  assert.equal(extractionInheritanceChanged({WORKBENCH_EXTRACTION_MODEL:'old'},{WORKBENCH_EXTRACTION_MODEL:'new'},{},{}),true);
  assert.equal(extractionInheritanceChanged({},{},{WORKBENCH_EXTRACTION_API_KEY:{is_set:true,revision:'old'}},{WORKBENCH_EXTRACTION_API_KEY:{is_set:true,revision:'new'}}),true);
  assert.equal(extractionInheritanceChanged({WORKBENCH_CHAT_MODEL:'a'},{WORKBENCH_CHAT_MODEL:'b'},{},{}),false);
});

test('friendly graph enablement selects a supported specialized strategy without overwriting configured strategies', () => {
  const empty='{"schema_version":1,"retrieval":{},"agent":{}}';
  const value=JSON.parse(updateQueryDefaults(empty,{graph:true}));
  assert.equal(value.retrieval.graph_strategy,'og_domain');
  assert.equal(value.retrieval.selection_strategy,'task_path_coverage');
  const custom='{"schema_version":1,"retrieval":{"graph_strategy":"relational_path","selection_strategy":"og_budgeted"},"agent":{}}';
  assert.equal(JSON.parse(updateQueryDefaults(custom,{graph:true})).retrieval.graph_strategy,'relational_path');
  assert.equal(JSON.parse(updateQueryDefaults(custom,{graph:true})).retrieval.selection_strategy,'og_budgeted');
});

test('changing to fast mode bounds retrieval budgets while keeping the separate Agent contract', () => {
  const value=JSON.parse(updateQueryDefaults('{"schema_version":1,"retrieval":{"profile":"deep","max_rounds":4,"max_model_calls":24,"self_alignment":true},"agent":{"max_search_rounds":4}}',{profile:'fast'}));
  assert.equal(value.retrieval.max_rounds,2);
  assert.equal(value.retrieval.max_model_calls,6);
  assert.equal(value.retrieval.self_alignment,false);
  assert.deepEqual(value.agent,{max_search_rounds:4});
});
