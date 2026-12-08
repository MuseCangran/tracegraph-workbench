import assert from 'node:assert/strict';
import {test} from 'node:test';
import {engineSettings} from '../lib/agent-config.ts';
test('new policy is explicitly forwarded to the agent snapshot',()=>{
  assert.deepEqual(engineSettings('standard','usability-v1'),{engine:'agent-v1',agent_config:{profile:'standard',budget_policy:'usability-v1'}});
});
import {runTimingLabel,runActivityLabel} from '../lib/run-presentation.ts';
test('restored waiting runs keep the queue clock fixed and advance execution',()=>{
  const run={status:'running',execution_state:'awaiting_response',timing:{submitted_at:'2026-11-16T00:00:00Z',started_at:'2026-11-16T00:00:20Z',finished_at:null,observed_at:'2026-11-16T00:00:50Z',queue_elapsed_seconds:20,execution_elapsed_seconds:30,queue_limit_seconds:300,execution_limit_seconds:600}};
  assert.equal(runTimingLabel(run,Date.parse('2026-11-16T00:01:00Z')),'排队 20 / 300 秒 · 执行 40 / 600 秒');
  assert.equal(runActivityLabel(run),'等待模型响应');
  assert.equal(runActivityLabel({...run,execution_state:'blocked'}),'运行受阻，详情见诊断');
});
