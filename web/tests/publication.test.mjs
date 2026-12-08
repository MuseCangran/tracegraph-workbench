import assert from 'node:assert/strict';
import {test} from 'node:test';
import {publicationState} from '../lib/publication.ts';

test('published source fallback stays usable and shows degraded knowledge quality',()=>{
 const state=publicationState({active_revision:'active',items:[{id:'active',status:'ready',
   extraction_quality:{status:'degraded',fallback_chunks:['c1','c2']}}]});
 assert.equal(state.ready,true);
 assert.match(state.label,/降级/);
 assert.doesNotMatch(publicationState({active_revision:'active',items:[{id:'old',status:'ready',
   extraction_quality:{status:'degraded',fallback_chunks:['c1']}}]}).label,/降级/);
});
test('updating a library retains access to its already published version',()=>{
 assert.deepEqual(publicationState({active_revision:'old',items:[{id:'new',status:'building'}]}),{ready:true,building:true,label:'正在更新，现有资料可继续使用'});
});
test('parsed or queued material never becomes query ready without a published revision',()=>{
 assert.equal(publicationState({active_revision:null,items:[]}).ready,false);
 assert.deepEqual(publicationState({active_revision:null,items:[{id:'new',status:'building'}]}),{ready:false,building:true,label:'正在准备问答资料'});
});

test('a deduplicated failed build is never announced as newly queued',async()=>{
 const {publicationSubmissionMessage}=await import('../lib/publication.ts');
 assert.equal(typeof publicationSubmissionMessage,'function');
 assert.match(publicationSubmissionMessage('failed'),/重试/);
 assert.doesNotMatch(publicationSubmissionMessage('failed'),/已提交|已排队/);
 assert.match(publicationSubmissionMessage('succeeded'),/无需重复/);
 assert.match(publicationSubmissionMessage('queued'),/已排队/);
});
