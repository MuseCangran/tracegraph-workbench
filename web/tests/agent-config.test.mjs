import assert from 'node:assert/strict';
import {test} from 'node:test';
import {engineSettings} from '../lib/agent-config.ts';
test('three user modes use the decision engine while legacy stays explicit',()=>{
  for(const profile of ['fast','standard','deep']) assert.deepEqual(engineSettings(profile),{engine:'agent-v1',agent_config:{profile}});
  assert.deepEqual(engineSettings('legacy'),{engine:'legacy'});
});
