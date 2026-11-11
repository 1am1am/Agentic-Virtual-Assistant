'use strict';
const SOURCE_HOSTS = {ctsv:'ctsv.hcmus.edu.vn',doanhoi:'doantn.hcmus.edu.vn',hcmus:'hcmus.edu.vn'};
const PARTICIPATION_LABELS = {quiz:'Trắc nghiệm', survey:'Khảo sát', assignment:'Bài thu hoạch', contest:'Cuộc thi trực tuyến'};
const CATEGORIES = ['all', 'drl', 'academic', 'quiz'];
function participationOf(item) {
  const value = item?.participation;
  if (!value || !Object.hasOwn(PARTICIPATION_LABELS, value.kind)) return null;
  return {
    kind: value.kind,
    self_paced: value.self_paced === true,
    deadline: typeof value.deadline === 'string' ? value.deadline.slice(0, 240) : null,
    questions: Number.isInteger(value.questions) && value.questions > 0 && value.questions <= 9999 ? value.questions : null,
    duration_minutes: Number.isInteger(value.duration_minutes) && value.duration_minutes > 0 && value.duration_minutes <= 999 ? value.duration_minutes : null,
  };
}
function safeActivity(item) {
  if(!item||typeof item!=='object'||typeof item.id!=='string'||!item.id||item.id.length>100||typeof item.title!=='string'||!item.title||item.title.length>300)return false;
  const community = item.source_id === 'community';
  if (community && item.url === null) return true;
  if (typeof item.url !== 'string' || item.url.length > 2048 || !/^https:\/\//i.test(item.url)) return false;
  try {const url=new URL(item.url);return url.protocol==='https:'&&(community||url.hostname===SOURCE_HOSTS[item.source_id])&&!!url.hostname&&!url.username&&!url.password;}catch{return false;}
}
function parseFollowing(raw) {
  try {if(typeof raw!=='string'||raw.length>2000000)return [];const data=JSON.parse(raw);if(!Array.isArray(data))return [];const ids=new Set();return data.filter(item=>safeActivity(item)&&!ids.has(item.id)&&ids.add(item.id)).slice(0,300).map(item=>({id:item.id,title:item.title,url:item.url,source_id:item.source_id,source_name:String(item.source_name||'').slice(0,100),source_short:String(item.source_short||'').slice(0,3),published_at:typeof item.published_at==='string'?item.published_at:null,mentions_drl:item.mentions_drl===true,academic:item.academic===true,start:typeof item.start==='string'?item.start:null,end:typeof item.end==='string'?item.end:null,source_time:typeof item.source_time==='string'?item.source_time.slice(0,240):null,participation:participationOf(item),excerpt:String(item.excerpt||'').slice(0,300)}));}catch{return [];}
}
function filterActivities(items,{query='',source='all',category='all'}={}) {
  const fold=value=>String(value||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').replace(/đ/g,'d').replace(/Đ/g,'D').toLowerCase();
  const term=fold(query).trim();
  return items.filter(item=>safeActivity(item)&&(source==='all'||item.source_id===source)&&(category!=='drl'||item.mentions_drl===true)&&(category!=='academic'||item.academic===true)&&(category!=='quiz'||participationOf(item))&&(!term||fold(item.title+' '+item.excerpt+' '+item.source_name).includes(term)));
}
if(typeof module!=='undefined'&&module.exports)module.exports={safeActivity,parseFollowing,filterActivities};
if(typeof document!=='undefined')document.addEventListener('DOMContentLoaded',()=>{
  const $=id=>document.getElementById(id),key='campusquest.following.v1';
  let items=[],following=[],category='all',active=null,pending=false,inference=false,publishing=false,publication=0;
  try {following=parseFollowing(localStorage.getItem(key));}catch{}
  const make=(tag,text,className)=>{const node=document.createElement(tag);node.textContent=text;if(className)node.className=className;return node;};
  const stamp=(value,includeTime=false)=>{try {const date=new Date(value);if(!value||!Number.isFinite(+date))return 'Chưa rõ ngày đăng';return new Intl.DateTimeFormat('vi-VN',{day:'2-digit',month:'2-digit',year:'numeric',...(includeTime?{hour:'2-digit',minute:'2-digit'}:{}),timeZone:'Asia/Ho_Chi_Minh'}).format(date);}catch{return 'Chưa rõ ngày đăng';}};
  const status=text=>{$('feed-status').textContent=text;};
  const persist=()=>{try {localStorage.setItem(key,JSON.stringify(following));}catch{status('Trình duyệt không lưu được danh sách. Bạn vẫn theo dõi được trong phiên này.');}};
  const follow=item=>{
    if(following.some(saved=>saved.id===item.id)){following=following.filter(saved=>saved.id!==item.id);}else{if(following.length>=300){status('Bạn đã theo dõi 300 bài. Hãy bỏ bớt một bài trước khi thêm.');return;}following.push(parseFollowing(JSON.stringify([item]))[0]);}
    persist();render();
  };
  const sendToAssistant=item=>{
    if(inference)return;
    $('post-detail').close();
    const current=items.find(value=>value.id===item.id)||item;
    window.dispatchEvent(new CustomEvent('campusquest:import',{detail:{url:current.url,text:typeof current.text==='string'?current.text:null}}));
  };
  const openDetail=item=>{
    active=items.find(value=>value.id===item.id)||item;
    $('post-detail-title').textContent=active.title;
    $('post-detail-meta').textContent=active.source_name+' · Đăng '+stamp(active.published_at);
    $('post-detail-text').textContent=active.text||active.excerpt||'Bài này không còn trong bản tin hiện tại. Mở nguồn để xem nội dung mới nhất.';
    $('post-detail-source').href=active.url;
    $('post-detail-source').hidden=!active.url;
    $('post-detail-import').hidden=!active.url&&!active.text;
    $('post-detail-import').textContent=participationOf(active)?.self_paced && !active.start ? 'Đọc bài →' : 'Đọc & so lịch →';
    $('post-detail').showModal();
  };
  const card=item=>{
    const participation = participationOf(item);
    const article=make('article','','post-card source-'+item.source_id);
    const head=make('div','','post-card-head'),avatar=make('span',item.source_short||'CQ','post-source-avatar');
    const byline=make('div','','post-byline');byline.append(make('strong',item.source_name||'Nguồn trường'),make('small','Đăng '+stamp(item.published_at)));
    const followed=following.some(saved=>saved.id===item.id),heart=make('button',followed?'♥':'♡','heart-button'+(followed?' following':''));heart.type='button';heart.setAttribute('aria-label',(followed?'Bỏ theo dõi ':'Theo dõi ')+item.title);heart.setAttribute('aria-pressed',String(followed));heart.addEventListener('click',()=>follow(item));head.append(avatar,byline,heart);
    const body=make('div','','post-card-body'),tags=make('div','','post-tags');
    if(item.mentions_drl){const tag=make('span',item.source_id==='community'?'Bài có nhắc ĐRL':'✧ Nguồn có nhắc ĐRL','drl-tag');if(item.drl_evidence)tag.title=item.drl_evidence;tags.append(tag);}
    if(item.academic)tags.append(make('span','Học thuật & kỹ năng','academic-tag'));
    if(participation)tags.append(make('span',PARTICIPATION_LABELS[participation.kind],'post-tag quiz-tag'));
    if(!tags.children.length)tags.append(make('span','Trải nghiệm & cộng đồng','community-tag'));
    const title=make('button',item.title,'post-title');title.type='button';title.addEventListener('click',()=>openDetail(item));
    const excerpt=make('p',item.excerpt||'Theo lịch sự kiện công khai của trường. Đối tượng và điều kiện tham gia cần xem ở bài gốc.','post-excerpt');
    const when=make('div','','post-time');
    const clock=make('span','◷','post-time-icon');clock.setAttribute('aria-hidden','true');
    const timeBody=make('div','','post-time-copy');
    const selfPaced = participation?.self_paced && !item.start;
    timeBody.append(make('span',selfPaced ? (participation.kind === 'contest' ? 'Thời gian dự thi' : 'Hạn / thời gian làm') : 'Thời gian','post-time-label'));
    if (selfPaced) {
      timeBody.append(make('strong',participation.deadline || item.source_time || 'Chưa ghi hạn làm','post-time-value'));
      const details = [];
      if (participation.questions) details.push(participation.questions + ' câu');
      if (participation.duration_minutes) details.push(participation.duration_minutes + ' phút làm bài');
      if (details.length) timeBody.append(make('span',details.join(' · '),'post-time-end'));
    } else if (item.start) {
      timeBody.append(make('strong', stamp(item.start, true), 'post-time-value'));
      if (item.end) timeBody.append(make('span', 'Đến ' + stamp(item.end, true), 'post-time-end'));
    } else {
      timeBody.append(make('strong', item.source_time || 'Xem lịch trong bài đăng', 'post-time-value'));
    }
    when.append(clock,timeBody);
    body.append(tags,title,excerpt,when);
    const footer=make('div','','post-card-footer');
    if (item.url) {
      const link=make('a','Bài gốc ↗','post-original');link.href=item.url;link.target='_blank';link.rel='noopener noreferrer';footer.append(link);
    }
    if (item.url || item.text) {
      const read=make('button',selfPaced?'Đọc bài →':'Đọc & so lịch →','post-read');read.type='button';read.disabled=inference;read.addEventListener('click',()=>sendToAssistant(item));footer.append(read);
    }
    article.append(head,body,footer);return article;
  };
  const empty=(message,link=false)=>{const node=make('div','','feed-empty');node.append(make('span','♡','empty-heart'),make('h3',message));if(link){const a=make('a','Khám phá hoạt động →','text-button');a.href='#feed';node.append(a);}return node;};
  const render=()=>{
    const filtered=filterActivities(items,{query:$('feed-search').value,source:$('feed-source').value||'all',category});
    $('feed-results').replaceChildren();filtered.forEach(item=>$('feed-results').append(card(item)));
    if(!filtered.length)$('feed-results').append(empty(items.length?'Chưa có bài phù hợp với bộ lọc.':'Bấm Cập nhật tin để lấy bài từ các nguồn.'));
    $('feed-count').textContent=filtered.length+' bài';$('follow-count').textContent=String(following.length);
    $('following-results').replaceChildren();following.forEach(saved=>$('following-results').append(card(items.find(item=>item.id===saved.id)||saved)));
    if(!following.length)$('following-results').append(empty('Lưu một hoạt động bạn thích nhé.',true));
    CATEGORIES.forEach(value=>{const node=$('filter-'+value);node.className='filter-chip'+(category===value?' active':'');node.setAttribute('aria-pressed',String(category===value));});
  };
  const load=async(refresh=false)=>{
    if(pending)return;pending=true;$('feed-refresh').disabled=true;$('feed-refresh').textContent=refresh?'Đang lấy tin…':'Đang tải…';status('');
    const before = publication;
    const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),65000);
    try{
      const response=await fetch(refresh?'/api/activities/refresh':'/api/activities',{method:refresh?'POST':'GET',...(refresh?{headers:{'Content-Type':'application/json'},body:'{}'}:{}),signal:abort.signal});
      if(!response.ok)throw new Error();const data=await response.json();if(!Array.isArray(data.items))throw new Error();
      const loaded = data.items.filter(safeActivity);
      const ids = new Set(loaded.map(item=>item.id));
      items = before === publication ? loaded : [...items.filter(item=>item.source_id==='community'&&!ids.has(item.id)),...loaded];
      $('feed-updated').textContent=data.updated_at?'Lấy tin lúc '+stamp(data.updated_at,true):'Chưa cập nhật';
      const failures=(data.sources||[]).filter(source=>source.status!=='synced');
      if(failures.length)status('Một số nguồn chưa đọc được. Các bài cũ được giữ và cần kiểm tra lại nguồn.');else if(data.notice)status(data.notice);
      render();
    }catch{status('Chưa tải được bản tin. Bài đã lưu vẫn ở mục Đang theo dõi.');render();}finally{clearTimeout(timer);pending=false;$('feed-refresh').disabled=inference;$('feed-refresh').textContent='↻ Cập nhật tin';}
  };
  $('open-announcement').addEventListener('click',()=>{
    $('publish-error').hidden=true;
    $('publish-dialog').showModal();
    $('publish-title').focus();
  });
  $('publish-close').addEventListener('click',()=>$('publish-dialog').close());
  $('publish-form').addEventListener('submit',async event=>{
    event.preventDefault();
    if(publishing)return;
    publishing=true;
    $('publish-button').disabled=true;
    $('publish-button').textContent='Đang đăng…';
    $('publish-error').hidden=true;
    const value = id => $(id).value.trim();
    const payload = {title:value('publish-title'),text:value('publish-text'),url:value('publish-url'),time_label:value('publish-time')};
    const abort = new AbortController();
    const timer = setTimeout(()=>abort.abort(),12000);
    try {
      const response = await fetch('/api/activities/community',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:abort.signal});
      const data = await response.json().catch(()=>null);
      if(!response.ok || !safeActivity(data?.item) || data.item.source_id!=='community') {
        throw new Error(response.status===400 && data?.error ? data.error : 'Chưa đăng được thông báo. Thử lại nhé.');
      }
      publication++;
      items=[data.item,...items.filter(item=>item.id!==data.item.id)];
      category='all';
      $('feed-search').value='';
      $('feed-source').value='all';
      $('publish-form').reset();
      $('publish-dialog').close();
      location.hash='feed';
      render();
      status(data.created ? 'Thông báo đã đăng lên bảng tin.' : 'Thông báo này đã có trên bảng tin.');
    } catch(error) {
      $('publish-error').textContent=error.name==='AbortError'?'Máy chủ phản hồi chậm. Bạn có thể thử đăng lại.':error.message;
      $('publish-error').hidden=false;
    } finally {
      clearTimeout(timer);
      publishing=false;
      $('publish-button').disabled=false;
      $('publish-button').textContent='Đăng thông báo';
    }
  });
  $('feed-search').addEventListener('input',render);$('feed-source').addEventListener('change',render);
  CATEGORIES.forEach(value=>$('filter-'+value).addEventListener('click',()=>{category=value;render();}));
  $('feed-refresh').addEventListener('click',()=>load(true));$('post-detail-close').addEventListener('click',()=>$('post-detail').close());
  $('post-detail-import').addEventListener('click',()=>{if(active)sendToAssistant(active);});
  $('post-detail').addEventListener('click',event=>{if(event.target===$('post-detail')){const box=$('post-detail').getBoundingClientRect();if(event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom)$('post-detail').close();}});
  window.addEventListener('nhip:state',event=>{inference=event.detail.pending;});
  window.addEventListener('campusquest:reset',()=>{following=[];try{localStorage.removeItem(key);}catch{}render();});
  render();load();
});
