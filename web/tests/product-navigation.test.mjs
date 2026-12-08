import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readProductLocation, productHref } from '../lib/product-navigation.ts';

test('chat is the default and unknown views cannot select internal surfaces', () => {
  assert.deepEqual(readProductLocation(''), { view: 'chat' });
  assert.deepEqual(readProductLocation('?view=unknown&conversation=private'), { view: 'chat' });
});
test('history selection survives URL round trips without leaking IDs into other surfaces', () => {
  const location = { view: 'chat', conversation: 'conversation/a + b' };
  assert.deepEqual(readProductLocation(productHref(location)), location);
  assert.deepEqual(readProductLocation('?view=libraries&conversation=old'), { view: 'libraries' });
  assert.equal(productHref({ view: 'explore' }), '?view=explore');
});
test('admin and diagnostics destinations restore while library IDs remain scoped', () => {
  for (const view of ['settings', 'quality', 'diagnostics', 'libraries', 'explore']) {
    assert.deepEqual(readProductLocation(`?view=${view}`), { view });
  }
  assert.deepEqual(readProductLocation('?view=chat&conversation='), { view: 'chat' });
});

test('library detail restores only the selected library and safely encodes its ID', () => {
  assert.equal(productHref({view:'libraries',library:'team/a & b'}),'?view=libraries&library=team%2Fa+%26+b');
  assert.deepEqual(readProductLocation('?view=libraries&library=team%2Fa+%26+b'),{view:'libraries',library:'team/a & b'});
  assert.deepEqual(readProductLocation('?view=settings&library=stale'),{view:'settings'});
});

test('task center navigation survives reload without carrying stale business IDs', () => {
  assert.deepEqual(readProductLocation('?view=tasks&conversation=old&library=old'), {view:'tasks'});
  assert.equal(productHref({view:'tasks'}),'?view=tasks');
});

test('publication can open a fresh chat with its library selected and reload safely',()=>{
  const next={view:'chat',library:'published/a & b'};
  assert.deepEqual(readProductLocation(productHref(next)),next);
  assert.deepEqual(readProductLocation('?view=chat&conversation=existing&library=stale'),{view:'chat',conversation:'existing'});
  assert.equal(productHref({view:'chat',conversation:'existing',library:'stale'}),'?view=chat&conversation=existing');
});
