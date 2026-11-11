import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url);
const {safeActivity,parseFollowing,filterActivities}=require('../web/feed.js');
const {prepareInput}=require('../web/app.js');
const first={id:'A',title:'Workshop Sống xanh',url:'https://ctsv.hcmus.edu.vn/news/workshop',source_id:'ctsv',source_name:'Phòng CTSV',excerpt:'Trải nghiệm',mentions_drl:true,academic:true};
const second={...first,id:'B',title:'Ngày hội cộng đồng',source_id:'doanhoi',url:'https://doantn.hcmus.edu.vn/ngay-hoi',mentions_drl:false,academic:false};

test('following accepts only official HTTPS source URLs, strips source text and deduplicates',()=>{
 const data=parseFollowing(JSON.stringify([{...first,text:'not persisted'},first,{...second,url:'javascript:alert(1)'}]));
 assert.equal(data.length,1);assert.equal(data[0].text,undefined);
 assert.equal(safeActivity({...first,url:'https://ctsv.hcmus.edu.vn.evil.test/post'}),false);
 assert.equal(safeActivity({...first,url:'https://user:pass@ctsv.hcmus.edu.vn/post'}),false);
});

test('discovery filters source mentions without inventing points eligibility',()=>{
 assert.deepEqual(filterActivities([first,second],{category:'drl'}),[first]);
 assert.deepEqual(filterActivities([first,second],{category:'academic'}),[first]);
 assert.deepEqual(filterActivities([first,second],{source:'doanhoi'}),[second]);
 assert.deepEqual(filterActivities([first,second],{query:'song xanh'}),[first]);
 assert.equal(first.points_value,undefined);
});

test('malformed and oversized bookmark storage recovers to an empty list',()=>{
 assert.deepEqual(parseFollowing('null'),[]);assert.deepEqual(parseFollowing('{'),[]);
 assert.deepEqual(parseFollowing('x'.repeat(2000001)),[]);
 assert.equal(parseFollowing(JSON.stringify(Array.from({length:301},(_,i)=>({...first,id:String(i)})))).length,300);
});

test('an explicit source post is read, while registration links stay in the pasted data',()=>{
 const text='Thông báo: Workshop xanh.\nĐăng ký: https://forms.gle/reg\nNguồn: https://www.facebook.com/share/p/abc/';
 assert.deepEqual(prepareInput(text),{mode:'TEXT',payload:text,source_url:'https://www.facebook.com/share/p/abc/'});
 assert.deepEqual(prepareInput('Đọc giúp mình bài này: https://www.facebook.com/share/p/abc/'),{mode:'URL',payload:'https://www.facebook.com/share/p/abc/',source_url:null});
 assert.equal(prepareInput('Workshop xanh. Xem chi tiết: https://ctsv.hcmus.edu.vn/news/xanh').mode,'TEXT');
 const caption='Workshop diễn ra 20/11/2026. Đăng ký https://forms.gle/reg. Xem thêm tại https://example.com/info';
 assert.equal(prepareInput(caption).mode,'TEXT');assert.equal(prepareInput(caption).payload,caption);
});
