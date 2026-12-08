import assert from 'node:assert/strict';
import {fitGraphCamera,resizeGraphCamera} from '../lib/graph-camera.ts';
const bounds={x:230,y:-145,w:4200,h:3100};
const viewport={w:900,h:650};
const initial={x:0,y:0,scale:1};
const fitted=resizeGraphCamera(initial,null,viewport,bounds);
assert.deepEqual(fitted,fitGraphCamera(bounds,viewport));
// User zooms into a region, pans, then hovers across nodes with different relation counts.
const zoomed={x:-740,y:1230,scale:fitted.scale*8};
const center=(camera,size)=>({x:(size.w/2-camera.x)/camera.scale,y:(size.h/2-camera.y)/camera.scale});
let camera=zoomed,previous=viewport;
for(const next of [{w:900,h:594},{w:900,h:574},{w:900,h:650},{w:900,h:650},{w:1500,h:950},viewport]){
 camera=resizeGraphCamera(camera,previous,next,bounds);
 assert.equal(camera.scale,zoomed.scale,'Hover, panel resize and fullscreen must not reset user zoom');
 const before=center(zoomed,viewport),after=center(camera,next);
 assert.ok(Math.abs(before.x-after.x)<1e-9&&Math.abs(before.y-after.y)<1e-9,'Keep the same viewed region');
 previous=next;
}
assert.deepEqual(camera,zoomed);
assert.equal(resizeGraphCamera(zoomed,viewport,viewport,{...bounds,w:6000}),zoomed,'A layout refresh alone must not fit the camera');
assert.equal(resizeGraphCamera(zoomed,viewport,{w:0,h:0},bounds),zoomed,'Ignore hidden canvas measurements');
assert.notEqual(fitGraphCamera(bounds,viewport).scale,zoomed.scale,'Explicit fit restores the overview');
console.log('PASS: hover/resize/fullscreen preserve zoom and viewed region; only initialization and explicit fit reset it.');

const {vectorViewBox}=await import('../lib/graph-camera.ts');
const b={x:-440,y:-290,w:880,h:580};
const parse=(v)=>v.split(' ').map(Number);
for(const size of [{w:600,h:400},{w:400,h:600},{w:1400,h:800}]) {
 const base=parse(vectorViewBox(b,{...size,x:0,y:0,scale:1}));
 const zoom=parse(vectorViewBox(b,{...size,x:0,y:0,scale:4}));
 assert.ok(Math.abs(base[2]/zoom[2]-4)<1e-9);
 assert.ok(Math.abs(base[0]+base[2]/2-(zoom[0]+zoom[2]/2))<1e-9);
 const pan=parse(vectorViewBox(b,{...size,x:120,y:0,scale:4}));
 assert.ok(Math.abs((zoom[0]-pan[0])*size.w/zoom[2]-120)<1e-9,'Pan stays in screen pixels at 400%');
}
console.log('PASS: vector viewBox zooms at 400% with stable center and pixel-correct panning.');
