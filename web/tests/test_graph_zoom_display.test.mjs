import assert from 'node:assert/strict';
import {categoryOpacity,nodeScreenRadius} from '../lib/graph-zoom-display.ts';
const fit=.12;
assert.equal(categoryOpacity(fit,fit),1);
assert.equal(categoryOpacity(fit*2,fit),1);
assert.equal(categoryOpacity(fit*2.5,fit),.5);
assert.equal(categoryOpacity(fit*3,fit),0);
assert.equal(categoryOpacity(fit*5,fit),0);
assert.equal(categoryOpacity(fit,fit),1,'Returning to overview restores categories');
const node={radius:24,hub:false};
for(const state of [{}, {selected:true}, {hovered:true}, {selected:true,hovered:true}]) {
 assert.equal(nodeScreenRadius({...node,...state},fit),2.88,'Selecting a small node must not enlarge it to 30px');
 assert.equal(nodeScreenRadius({...node,...state},2),48);
}
assert.equal(nodeScreenRadius({radius:16,hub:true},fit),26);
console.log('PASS: categories fade from 2x to 3x zoom; selection and hover never change node radius.');
