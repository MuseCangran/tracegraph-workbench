import assert from 'node:assert/strict';
import {test} from 'node:test';
import {shouldSendQuestion,conversationScope,citationNumber} from '../lib/run-presentation.ts';
test('IME composition and shift enter never send a question',()=>{
 assert.equal(shouldSendQuestion('Enter',false,true),false);
 assert.equal(shouldSendQuestion('Enter',true,false),false);
 assert.equal(shouldSendQuestion('Enter',false,false),true);
});
test('history restores its own authorized scope or remains read only',()=>{
 assert.deepEqual(conversationScope([{scope:{revisions:{a:'rev'}}}],['a']),{kb:'a',readOnly:false});
 assert.deepEqual(conversationScope([{scope:{revisions:{a:'rev'}}}],['b']),{kb:'',readOnly:true});
 assert.deepEqual(conversationScope([{}],['b']),{kb:'',readOnly:true});
});
test('only citations actually belonging to this run create evidence links',()=>{
 assert.equal(citationNumber('#evidence-E1',['E1']),0);
 assert.equal(citationNumber('#evidence-E2',['E1']),-1);
 assert.equal(citationNumber('javascript:alert(1)',['E1']),-1);
});

test('a profile-only default resets inherited budgets before explicit overrides',async()=>{
 const {retrievalDefaults}=await import('../lib/run-presentation.ts');
 const standard={profile:'standard',max_model_calls:14,max_tool_calls:12,max_rounds:3,deadline_seconds:180};
 assert.equal(retrievalDefaults(standard,{profile:'fast'}).max_model_calls,6);
 assert.equal(retrievalDefaults(standard,{profile:'fast',max_model_calls:4}).max_model_calls,4);
});
