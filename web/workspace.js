'use strict';
if(typeof document!=='undefined')document.addEventListener('DOMContentLoaded',()=>{
 const $=id=>document.getElementById(id);
 const route=()=>{
  const hash=location.hash.slice(1),view=['assistant','schedule','sources','help','following','drl'].includes(hash)?hash:'feed';
  const titles={feed:['Khám phá','Khám phá một điều mới ✧','Hoạt động, seminar và những trải nghiệm đáng để thử.'],following:['Đang theo dõi','Những điều bạn đang quan tâm ♡','Xem lại bài đã lưu, đối chiếu nguồn và sắp xếp lịch tham gia.'],assistant:['Đọc thông báo','Hoạt động tiếp theo của bạn ✧','Dán thông báo, link bài đăng hoặc cả hai vào cùng một chỗ.'],schedule:['Lịch bận','Dành chỗ cho điều quan trọng ♡','Thêm lịch học và những cuộc hẹn cần giữ.'],sources:['Nguồn tin','Ghé những nơi bạn tin ✧','Các kênh chính thống của HCMUS, ở cùng một chỗ.'],help:['Hướng dẫn','Có CampusQuest đi cùng ♡','Một chút hướng dẫn trước khi bắt đầu.'],drl:['Điểm rèn luyện','Điểm rèn luyện dự kiến ✧','Biết trước mỗi hoạt động thực sự cộng bao nhiêu điểm.']};
  $('breadcrumb-title').textContent=titles[view][0];$('page-title').textContent=titles[view][1];$('page-description').textContent=titles[view][2];
  $('read-announcement-link').hidden=view==='assistant';
  $('workspace-grid').setAttribute('data-view',view);$('main').hidden=view==='schedule';
  ['feed','following','assistant','sources','help','drl'].forEach(name=>{$(name+'-view').hidden=name!==view;});
  $('schedule-column').hidden=!['assistant','schedule'].includes(view);$('schedule-column').setAttribute('role',view==='schedule'?'main':'complementary');$('skip-to-main').setAttribute('href',view==='schedule'?'#schedule-column':'#main');
  ['feed','following','schedule','drl','sources','help'].forEach(name=>{const node=$('nav-'+name);node.className='nav-item'+(name===view?' active':'');if(name===view)node.setAttribute('aria-current','page');else node.removeAttribute('aria-current');});
  if(view==='schedule')$('busy-details').open=true;
  if(['feed','following','assistant','schedule','sources','help','drl'].includes(hash))window.scrollTo({top:0,behavior:'instant'});
 };
 const sync=detail=>{
  const extracted=detail?!!detail.extraction:!$('review-section').hidden,result=detail?!!detail.result:!$('result-content').hidden;
  $('step-input').className=extracted?'done':'current';$('step-review').className=result?'done':extracted?'current':'';$('step-result').className=result?'current':'';
  $('nav-busy-count').textContent=$('busy-count').textContent;$('character-count').textContent=[...$('announcement').value].length.toLocaleString('vi-VN')+' / 100.000';
  const prepared=prepareInput($('announcement').value);$('composer-hint').textContent=prepared.mode==='URL'?'↗ CampusQuest sẽ đọc bài từ link nguồn.':'Nội dung hoặc link bài đăng, CampusQuest đọc cùng bạn.';
  ['event','busy'].forEach(prefix=>['start','end'].forEach(field=>{const value=$(prefix+'-'+field).value;$(prefix+'-'+field+'-preview').textContent=value?value.slice(0,10).split('-').reverse().join('/')+' · '+value.slice(11,16):'';}));
 };
 window.addEventListener('hashchange',route);window.addEventListener('nhip:state',event=>sync(event.detail));$('open-busy').addEventListener('click',()=>{$('busy-details').open=true;$('busy-title').focus();});route();sync();
});
