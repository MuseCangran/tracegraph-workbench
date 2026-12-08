import assert from 'node:assert/strict';
import {test} from 'node:test';
import {applyAgentEvent,initialAgentState} from '../lib/agent-events.ts';

test('replayed events do not duplicate text; reset and final replace draft',()=>{
  let state=initialAgentState('r');
  const event={kind:'draft_delta',run_id:'r',sequence:1,draft_version:1,text:'old'};
  state=applyAgentEvent(state,event);
  assert.deepEqual(applyAgentEvent(state,event),state);
  state=applyAgentEvent(state,{kind:'draft_reset',run_id:'r',sequence:2,draft_version:2});
  assert.equal(state.text,'');
  state=applyAgentEvent(state,{...event,sequence:3,draft_version:2,text:'new'});
  state=applyAgentEvent(state,{kind:'final',run_id:'r',sequence:4,draft_version:2,answer:'verified'});
  assert.equal(state.text,'verified');assert.equal(state.final,true);
  assert.deepEqual(applyAgentEvent(state,{...event,sequence:5,draft_version:2}),state);
});
test('cancelled streams ignore late data and another run cannot replace the view',()=>{
  let state=initialAgentState('r');
  assert.deepEqual(applyAgentEvent(state,{kind:'draft_delta',run_id:'other',sequence:1,draft_version:1,text:'private'}),state);
  state=applyAgentEvent(state,{kind:'cancelled',run_id:'r',sequence:2});
  assert.equal(state.interrupted,true);
  assert.deepEqual(applyAgentEvent(state,{kind:'draft_delta',run_id:'r',sequence:3,draft_version:1,text:'late'}),state);
});
test('tool results update the matching action and preserve unknown usage',()=>{
  let state=initialAgentState('r');
  state=applyAgentEvent(state,{kind:'tool_started',run_id:'r',sequence:1,tool_call_id:'call',tool:'read_image',action_step:1});
  state=applyAgentEvent(state,{kind:'tool_result',run_id:'r',sequence:2,tool_call_id:'call',tool:'read_image',status:'error',stop_reason:'timeout',duration_ms:42,usage:{unknown_usage_calls:1}});
  assert.equal(state.tools.length,1);assert.equal(state.tools[0].status,'error');
  assert.equal(state.tools[0].stop_reason,'timeout');assert.equal(state.tools[0].usage.unknown_usage_calls,1);
});
