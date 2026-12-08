import assert from 'node:assert/strict';
import {test} from 'node:test';
import {sourceViewport,locatorLabel} from '../lib/media-locators.ts';

test('image region scales with its original dimensions',()=>{
  const result=sourceViewport({kind:'image',width:200,height:100,bbox:[20,10,60,30]}, {width:200,height:100},{width:400,height:200});
  assert.deepEqual(result.region,{left:40,top:20,width:80,height:40});
});
test('PDF clockwise rotation maps all corners before scaling',()=>{
  const result=sourceViewport({kind:'pdf',page:2,page_width:200,page_height:100,rotation:90,bbox:[20,10,60,30]}, {width:100,height:200},{width:200,height:400});
  assert.deepEqual(result.region,{left:140,top:40,width:40,height:80});
});
test('DOCX locations never invent a page number and invalid bounds are rejected',()=>{
  assert.equal(locatorLabel({kind:'docx',element_id:'element-3',ordinal:3}),'DOCX · element-3');
  assert.throws(()=>sourceViewport({kind:'image',width:100,height:100,bbox:[0,0,200,20]},{width:100,height:100},{width:200,height:200}),/范围/);
  assert.match(locatorLabel({kind:'table',sheet:'参数',cell_range:'B2:B4'}),/参数.*B2:B4/);
});
