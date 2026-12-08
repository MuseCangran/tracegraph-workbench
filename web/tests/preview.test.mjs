import assert from 'node:assert/strict';
import {test} from 'node:test';
import {previewResponse} from '../dev/preview-data.ts';

test('preview enters a clearly identified synthetic workspace without credentials', () => {
  const session=previewResponse('GET','/api/session');
  assert.equal(session.status,200);
  assert.equal(session.body.preview,true);
  assert.equal(previewResponse('GET','/api/knowledge-bases').body.length,2);
  const conversation=previewResponse('GET','/api/rag/conversations/preview-conversation').body;
  assert.match(conversation.turns[0].answer,/演示/);
});
test('preview rejects every mutation and never falls back to a real API', () => {
  for(const method of ['POST','PUT','PATCH','DELETE']) {
    for(const path of ['/api/runs','/api/knowledge-bases','/api/admin/settings','/api/session']) {
      assert.equal(previewResponse(method,path).status,405);
    }
  }
  assert.equal(previewResponse('GET','/api/not-implemented').status,404);
  assert.equal(previewResponse('GET','/api/tasks/ragas/catalog').status,404);
});
test('preview supports document, source and task detail navigation', () => {
  const document=previewResponse('GET','/api/knowledge-bases/preview-library/documents').body.items[0];
  assert.equal(previewResponse('GET',`/api/document-versions/${document.version.id}/blocks`).body.total,1);
  const task=previewResponse('GET','/api/tasks?include_ragas=false').body.items[0];
  assert.equal(previewResponse('GET',`/api/tasks/${task.kind}/${task.id}`).body.can_cancel,false);
  assert.equal(previewResponse('GET','/api/runs/preview-run/knowledge-graph').body.nodes.length,2);
});
