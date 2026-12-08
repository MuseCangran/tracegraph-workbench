import assert from 'node:assert/strict';
import { test } from 'node:test';
import { branchUrl, canContinue, exportConversation } from '../lib/conversations.ts';

const conversation = { id: 'chat-1', title: '研究线索', index_version: 'revision-1',
  turns: [{ question: 'Alice 在哪里工作？', method: 'local',
    response: { answer: 'Alice 在 Acme 工作。', sources: [], index_version: 'revision-1' } }] };

test('editing a turn addresses a new branch from its prefix', () => {
  assert.equal(branchUrl('chat-1', 0), '/api/conversations/chat-1/branches');
  assert.equal(canContinue(conversation, 'revision-1'), true);
  assert.equal(canContinue(conversation, 'revision-2'), false);
});

test('export includes the transcript and provenance without bulky native context', () => {
  const markdown = exportConversation(conversation);
  assert.match(markdown, /# 研究线索/);
  assert.match(markdown, /索引版本：revision-1/);
  assert.match(markdown, /Alice 在哪里工作？/);
  assert.match(markdown, /Alice 在 Acme 工作。/);
  assert.doesNotMatch(markdown, /native_context|context_data/);
});
