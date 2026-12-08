import {strict as assert} from 'node:assert';
import {graphClusterColors, CLUSTER_PALETTE, FALLBACK_CLUSTER_COLOR} from '../lib/graph-cluster-colors.ts';
import {entityOverviewGraph} from '../lib/graph-overview.ts';

const graph={metadata:{strategy:'graphrag',pipeline_version:2},nodes:[
  {id:'a',type:'试验方法',title:'方法甲'}, {id:'b',type:'试验方法',title:'方法乙'},
  {id:'c',type:'设备',title:'设备甲'}, {id:'d',type:'条件',title:'条件甲'},
],edges:[{id:'e',source:'a',target:'c',predicate:'用于'}]};
const colors=graphClusterColors(graph);
const overview=entityOverviewGraph(graph,[]);
for(const hub of overview.categoryNodes) for(const member of hub.members) {
  assert.equal(colors.typeColor(hub.type),colors.nodeColor(member.id),'Every category circle and member must share one color');
}
for(const node of overview.nodes) for(const member of node.members) assert.equal(colors.typeColor(node.type),colors.nodeColor(member.id));
assert.notEqual(colors.nodeColor('a'),colors.nodeColor('c'));
assert.notEqual(colors.nodeColor('c'),colors.nodeColor('d'));
assert.equal(colors.nodeColor('a'),colors.nodeColor('b'),'Even disconnected members of a visible cluster must have one color');
const reordered=graphClusterColors({nodes:[...graph.nodes].reverse()});
for(const node of graph.nodes) assert.equal(colors.nodeColor(node.id),reordered.nodeColor(node.id));
assert.equal(graphClusterColors({nodes:[]}).nodeColor('missing'),FALLBACK_CLUSTER_COLOR);
assert.ok(graph.nodes.every(n=>CLUSTER_PALETTE.includes(colors.nodeColor(n.id))));
console.log('PASS: visible category circles and members share colors, stable across views and order.');
