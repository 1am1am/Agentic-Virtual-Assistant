import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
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

test('community posts can be filtered and saved with or without a public source',()=>{
 const community={...first,id:'C',source_id:'community',source_name:'Cộng đồng',url:null};
 assert.equal(safeActivity(community),true);
 assert.equal(parseFollowing(JSON.stringify([community]))[0].url,null);
 assert.deepEqual(filterActivities([first,community],{source:'community'}),[community]);
 assert.equal(safeActivity({...community,url:'https://web.facebook.com/osa.hcmus/posts/example'}),true);
 assert.equal(safeActivity({...community,url:'javascript:alert(1)'}),false);
});

test('the Add announcement button publishes to the shared feed without opening schedule review', async ()=>{
 class Element {
  constructor(){this.value='';this.children=[];this.handlers={};this.open=false;}
  addEventListener(name,callback){this.handlers[name]=callback;}
  append(...children){this.children.push(...children);}
  replaceChildren(...children){this.children=children;}
  setAttribute(){}
  showModal(){this.open=true;}
  close(){this.open=false;}
  reset(){}
  focus(){}
 }
 const nodes=new Map();
 const get=id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id);};
 const requests=[];
 const item={id:'C',title:'Seminar cộng đồng',text:'Cùng chia sẻ kinh nghiệm.',source_id:'community',source_name:'Cộng đồng',url:null};
 const location={hash:'#assistant'};
 let mount;
 runInNewContext(readFileSync(new URL('../web/feed.js',import.meta.url),'utf8'),{
  document:{getElementById:get,createElement:()=>new Element(),addEventListener:(_,callback)=>{mount=callback;}},
  window:{addEventListener(){}},localStorage:{getItem:()=>null},
  fetch:async(path,options)=>{
   requests.push({path,options});
   return {ok:true,json:async()=>path==='/api/activities'?{items:[]}:{item,created:true}};
  },location,URL,Intl,AbortController,setTimeout,clearTimeout,
 });
 mount();
 await new Promise(setImmediate);
 get('open-announcement').handlers.click();
 assert.equal(get('publish-dialog').open,true);
 get('publish-title').value=item.title;
 get('publish-text').value=item.text;
 await get('publish-form').handlers.submit({preventDefault(){}});
 assert.equal(requests.at(-1).path,'/api/activities/community');
 assert.equal(JSON.parse(requests.at(-1).options.body).title,item.title);
 assert.equal(get('publish-dialog').open,false);
 assert.equal(location.hash,'feed');
 assert.match(get('feed-status').textContent,/đã đăng lên bảng tin/);
 assert.equal(get('feed-count').textContent,'1 bài');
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

const {sessionOptions,reviewWarnings}=require('../web/app.js');
test('session choices contain only fixed, complete, deduplicated reviewed alternatives',()=>{
 const fixed=JSON.stringify({kind:'FIXED',start_time:['2026-11-20T08:30'],end_time:['2026-11-20T11:00'],location:['Hội trường A']});
 const window=JSON.stringify({kind:'WINDOW',start_time:['2026-11-20T08:30'],end_time:['2026-11-20T11:00']});
 const flags=[{field:'start_time',detail:'MULTIPLE_SESSIONS',values:[fixed,window,fixed,'invalid']}];
 assert.deepEqual(sessionOptions(flags),[{start:'2026-11-20T08:30',end:'2026-11-20T11:00',location:'Hội trường A'}]);
 assert.deepEqual(sessionOptions([...flags,{detail:'REVISION_REQUIRES_REVIEW'}]),[]);
});
test('failed extraction warnings identify AI matching failure without questioning the source',()=>{
 const flags=['start_time','end_time'].map(field=>({field,detail:'MULTIPLE_SESSIONS',status:'MISSING'}));
 assert.equal(reviewWarnings(flags).length,1);
 assert.match(reviewWarnings([{field:'title',detail:'UNVERIFIED_EVIDENCE'}])[0],/AI.*nguyên văn/);
});
