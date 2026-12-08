import assert from 'node:assert/strict';
import { test } from 'node:test';
import { filterCommunity, methods } from '../lib/mainline.ts';
import { entityOverviewGraph } from '../lib/graph-overview.ts';

const graph = {workspace:'official',synthetic:false,endpoint_kind:'id',revision:'revision-one',
  nodes:[{id:'a',title:'Same',type:'PERSON'},{id:'b',title:'Same',type:'PERSON'},{id:'c',title:'Acme',type:'ORGANIZATION'}],
  edges:[{id:'ac',source:'a',target:'c'},{id:'bc',source:'b',target:'c'}],
  communities:[{community:1,level:0,entity_ids:['a','c'],relationship_ids:['ac']}],
  stats:{entities:3,relationships:2},metadata:{strategy:'graphrag',pipeline_version:2}};

test('community filtering preserves official snapshot and input graph',()=>{
  const before=JSON.stringify(graph);
  const selected=filterCommunity(graph,1);
  assert.deepEqual(selected.nodes.map(n=>n.id),['a','c']);
  assert.deepEqual(selected.edges.map(e=>e.id),['ac']);
  assert.equal(selected.revision,'revision-one');
  assert.equal(JSON.stringify(graph),before);
  assert.equal(filterCommunity(graph,null),graph);
  assert.throws(()=>filterCommunity(graph,99),/社区/);
});
test('official same-name entities remain distinct in the reused canvas',()=>{
  const view=entityOverviewGraph(graph,[],true);
  assert.deepEqual(view.nodes.map(n=>n.id).sort(),['a','b','c']);
});
test('only four official query methods are offered',()=>{
  assert.deepEqual(methods,['local','global','drift','basic']);
});
