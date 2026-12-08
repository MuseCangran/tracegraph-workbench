import assert from 'node:assert/strict';
import {entityOverviewGraph} from '../lib/graph-overview.ts';
import {circleNodeLabel} from '../lib/graph-node-label.ts';
const classes=[{id:'Component',labelZh:'组件',parents:['Root']},{id:'QuantityAndValue',labelZh:'量种与量值',parents:['Root'],abstractModule:true},{id:'Root',labelZh:'领域实体',parents:[],abstractModule:true}];
const graph={nodes:[{id:'wing',title:'机翼',type:'Component'},{id:'generic',title:'组件',type:'Component'},{id:'weight',title:'重量',type:'QuantityAndValue'},{id:'quantity',title:'量种与量值',type:'QuantityAndValue'}],edges:[{id:'real',source:'wing',target:'weight',predicate:'hasQuantity'},{id:'generic-link',source:'generic',target:'quantity',predicate:'hasQuantity'}]};
const before=JSON.stringify({graph,classes});
for(const aggregate of [true,false]){
 const view=entityOverviewGraph(graph,classes,aggregate);
 assert.deepEqual(new Set(view.nodes.map(n=>n.title)),new Set(['机翼','重量']));
 assert.ok(view.nodes.every(n=>!n.hub));
 assert.ok(view.links.every(e=>e.kind==='relation'));
 assert.deepEqual(view.links.flatMap(e=>e.edgeIds),['real']);
 for(const edge of view.links){assert.ok(view.nodeById.has(edge.source));assert.ok(view.nodeById.has(edge.target));}
}
assert.equal(JSON.stringify({graph,classes}),before,'Hide abstract display nodes without deleting source data or ontology');
for(const name of ['机翼','F-15B飞机','F-15B/PFT构型','F-15B/PFT高温振动联合试验构型','WWWWWWWWW','温度 e\u0301']){
 const text=circleNodeLabel(name,52);
 assert.ok(text.lines.length>=1&&text.lines.length<=3);
 assert.equal(text.startY,-(text.lines.length-1)*text.lineHeight/2,'Center the label vertically inside its circle');
 assert.ok(Math.abs(text.startY)+text.fontSize/2<52,'No label below the circle');
}
assert.deepEqual(circleNodeLabel('机翼',52).lines,['机翼']);
assert.equal(circleNodeLabel('F-15B/PFT构型',52).lines.join(''),'F-15B/PFT构型');
assert.ok(circleNodeLabel('非常长的飞机发动机试验构型实体名称',52).lines.at(-1).endsWith('…'));
console.log('PASS: only concrete global nodes; ontology/source records intact; names centered and wrapped inside circles.');

// Resolved entities with the same label may have different source identities.
for (const version of [2, 3, 4]) {
 const resolved = {metadata:{pipeline_version:version}, nodes:[
  {id:'a',title:'传感器',type:'Component'}, {id:'b',title:'传感器',type:'Component'},
  {id:'x',title:'机翼',type:'Component'}], edges:[
  {id:'ax',source:'a',target:'x',predicate:'installedOn'},
  {id:'bx',source:'b',target:'x',predicate:'installedOn'}]};
 const view = entityOverviewGraph(resolved, classes, true);
 assert.deepEqual(new Set(view.nodes.map(n=>n.id)), new Set(['a','b','x']));
 assert.equal(view.links.length, 2, 'Preserve distinct entity relationships after backend resolution');
}
