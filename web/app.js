'use strict';
function toISO(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?$/.test(value)) return null;
  const [year, month, day, hour, minute, seconds = '0'] = value.split(/[-T:]/);
  if (+year < 1000 || +month < 1 || +month > 12 || +day < 1 || +day > new Date(Date.UTC(+year, +month, 0)).getUTCDate() || +hour > 23 || +minute > 59 || +seconds >= 60) return null;
  return value + (value.length === 16 ? ':00' : '') + '+07:00';
}
function validateEvent(event) {
  const errors = [];
  if (typeof event?.title !== 'string' || !event.title.trim()) errors.push('Cần bổ sung tên hoạt động.');
  if (typeof event?.title === 'string' && [...event.title].length > 300) errors.push('Tên hoạt động tối đa 300 ký tự.');
  if (event?.location !== undefined && (typeof event.location !== 'string' || [...event.location].length > 300)) errors.push('Địa điểm tối đa 300 ký tự.');
  const start = toISO(event.start), end = toISO(event.end);
  if (!start) errors.push('Cần bổ sung ngày giờ bắt đầu hợp lệ.');
  if (!end) errors.push('Cần bổ sung ngày giờ kết thúc hợp lệ.');
  const exact = value => value.slice(0, 19) + '.' + (value.slice(19).split('+')[0].replace('.', '') || '').padEnd(6, '0');
  if (start && end && exact(end) <= exact(start)) errors.push('Giờ kết thúc phải sau giờ bắt đầu.');
  return errors;
}
function validSource(value) {
  if (value === '') return true;
  if (typeof value !== 'string' || [...value].length > 2048 || /[\s\x00-\x1f\x7f]/.test(value)) return false;
  try { const url = new URL(value); return /^https?:\/\//i.test(value) && ['http:', 'https:'].includes(url.protocol) && !!url.hostname && !url.username && !url.password; } catch { return false; }
}
function toLocal(value) {
  if (typeof value !== 'string') return '';
  const match = value.match(/^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})(?::(\d{2})(\.\d{1,6})?)?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/);
  if (!match || !toISO(match[1] + (match[2] ? ':' + match[2] + (match[3] || '') : ''))) return '';
  const timestamp = Date.parse(match[1] + ':00' + match[4]);
  if (!Number.isFinite(timestamp)) return '';
  const local = new Date(timestamp + 7 * 3600000).toISOString().slice(0, 16);
  if (!toISO(local)) return '';
  return local + (match[2] && (match[2] !== '00' || match[3]) ? ':' + match[2] + (match[3] || '') : '');
}
function prepareInput(raw) {
  if (typeof raw !== 'string' || !raw.trim()) return {error:'Hãy dán thông báo hoặc link bài đăng.'};
  const urls=[...raw.matchAll(/https?:\/\/[^\s<>"']+/gi)].map(match=>match[0].replace(/[.,;!?\u3002]+$/g,''));
  const isForm=url=>{try {const u=new URL(url);return /(^|\.)(forms\.gle|forms\.google\.com|docs\.google\.com)$/.test(u.hostname)||/\/forms?\//i.test(u.pathname);}catch{return true;}};
  const isPost=url=>{try {const u=new URL(url);return ((u.hostname==='facebook.com'||u.hostname.endsWith('.facebook.com'))&&(/\/(posts|share\/p|permalink|story)\b/.test(u.pathname)||u.searchParams.has('story_fbid')))||((u.hostname==='hcmus.edu.vn'||u.hostname.endsWith('.hcmus.edu.vn'))&&u.pathname!=='/'&&!/\.(pdf|png|jpg|jpeg)$/i.test(u.pathname));}catch{return false;}};
  const explicit=[...raw.matchAll(/^(?:nguồn|link bài(?: đăng)?|bài nguồn)\s*[:：-]\s*(https?:\/\/[^\s<>"']+)/gmi)].map(match=>match[1].replace(/[.,;!?]+$/g,''));
  if(explicit.length>1)return {error:'Hãy chọn một bài nguồn cho mỗi lần nhập.'};
  const alone=/^https?:\/\//i.test(raw.trim())&&validSource(raw.trim());
  const remaining=urls.length===1 ? raw.replace(urls[0],'').trim() : '';
  const request=urls.length===1 && remaining.length<100 && /^(?:(?:hãy|bạn|giúp|mình|tôi|tui|đọc|xem|phân tích|thông tin|bài|này|đăng|link|nguồn|với|nha|nhé|cho)|[\s:：,!.?–-])+$/iu.test(remaining);
  const source=explicit[0] || (urls.filter(isPost).length===1?urls.find(isPost):null);
  if(alone||request){const url=alone?raw.trim():(explicit[0]||urls[0]);if(!validSource(url)||isForm(url))return {error:'Cần link bài đăng, không phải link đăng ký.'};return {mode:'URL',payload:url,source_url:null};}
  if(source&&(!validSource(source)||isForm(source)))return {error:'Cần link bài nguồn hợp lệ, không phải link đăng ký.'};
  return {mode:'TEXT',payload:raw,source_url:source};
}
function parseSaved(raw) {
  const empty = { busy: [], preferences: [] };
  try {
    if (typeof raw !== 'string' || raw.length > 2000000) return empty;
    const data = JSON.parse(raw);
    if (!data || typeof data !== 'object') return empty;
    const interval = x => x && typeof x.title === 'string' && typeof x.start === 'string' && typeof x.end === 'string' && x.start.endsWith('+07:00') && x.end.endsWith('+07:00') && !validateEvent({ ...x, start: toLocal(x.start), end: toLocal(x.end) }).length;
    const ids = new Set();
    return {
      busy: Array.isArray(data.busy) ? data.busy.filter(x => interval(x) && typeof x.id === 'string' && x.id.length > 0 && x.id.length <= 300 && typeof x.location === 'string' && !ids.has(x.id) && ids.add(x.id)).slice(0, 300).map(x => ({ id: x.id, title: x.title, start: x.start, end: x.end, location: x.location, ...(typeof x.participation_id === 'string' && x.participation_id.length > 0 && x.participation_id.length <= 300 ? { participation_id: x.participation_id } : {}) })) : [],
      preferences: Array.isArray(data.preferences) ? data.preferences.filter(x => interval(x) && ['Giữ hoạt động', 'Giữ lịch bận', 'Xử lý sau'].includes(x.choice)).slice(-300).map(x => ({ title: x.title, start: x.start, end: x.end, choice: x.choice })) : []
    };
  } catch { return empty; }
}
function translateWarnings(values) {
  const fields = { title: 'tên hoạt động', start: 'ngày giờ bắt đầu', end: 'ngày giờ kết thúc', location: 'địa điểm' };
  return (Array.isArray(values) ? values : []).filter(value => typeof value === 'string').flatMap(value => {
    if (value.startsWith('Local AI semantic suggestions') || value.startsWith('Rules fallback:') || value === 'No travel-time or attendance guarantee') return [];
    if (value.startsWith('Missing: ')) return ['Chưa tìm thấy ' + (fields[value.slice(9)] || 'thông tin') + ' trong nguồn. Bạn cần kiểm tra và bổ sung.'];
    if (value.startsWith('Conflicting/ambiguous: ')) return ['Có nhiều thông tin khác nhau về ' + (fields[value.slice(23)] || 'thời gian') + '. Hãy đối chiếu lại nguồn.'];
    if (value.startsWith('Ambiguous or incomplete time:')) return ['Chưa xác định được thời gian hoạt động từ dòng: ' + value.slice(29).trim()];
    if (value.startsWith('Invalid date/time:')) return ['Ngày giờ trong nguồn chưa hợp lệ: ' + value.slice(18).trim()];
    if (value.startsWith('Invalid interval:')) return ['Giờ kết thúc chưa sau giờ bắt đầu. Không tự suy đoán hoạt động kéo dài qua đêm.'];
    if (/duration/i.test(value)) return ['Thời lượng trong nguồn chưa rõ hoặc không hợp lệ. Hãy xác minh giờ kết thúc.'];
    return [value];
  });
}
function resultReason(data) {
  if (data.status === 'clear') return 'Không có khoảng trùng trong lịch bận bạn đã nhập và xác nhận.';
  if (data.status === 'conflict') return 'Hoạt động trùng với ' + (Array.isArray(data.conflicts) ? data.conflicts.length : 0) + ' khoảng bận. Bạn xem chi tiết và chọn cách sắp xếp nhé.';
  if (data.reason === 'Event requires a complete valid timezone-aware interval') return 'Hãy bổ sung ngày giờ bắt đầu và kết thúc hợp lệ cho hoạt động.';
  if (data.reason === 'A busy interval is missing or invalid; review the complete schedule') return 'Có khoảng bận thiếu hoặc sai thời gian. Hãy rà soát lại lịch của bạn.';
  return 'Hãy đối chiếu giờ hoạt động và thêm các khoảng bận trước khi so lịch.';
}
function extractionFailure(message) {
  const text = typeof message === 'string' ? message.trim() : '';
  if (/hết.*(?:lượt|hạn mức)|lượt.*hết|giới hạn|429/i.test(text)) return 'Lượt đọc AI đang tạm giới hạn. Bạn thử lại sau, hoặc tự nhập thông tin hoạt động.';
  return 'Chưa đọc được thông báo lần này' + (text ? ': ' + text.replace(/[.\s]+$/, '') : '') + '. Bạn có thể thử lại hoặc tự nhập thông tin hoạt động.';
}
function manualDraft(raw, sourceUrl) {
  let hash = 2166136261;
  for (const char of String(raw) + '\u0000' + String(sourceUrl || '')) { hash ^= char.codePointAt(0); hash = Math.imul(hash, 16777619) >>> 0; }
  const missing = ['title', 'location', 'start_time', 'end_time'].map(field => ({ field, status: 'MISSING', detail: 'MANUAL_ENTRY', values: [] }));
  return { activity_id: 'MANUAL-' + hash.toString(16).padStart(8, '0') + '-' + [...String(raw)].length.toString(16), title: null, source_text: String(raw), source_url: sourceUrl || null,
    location: null, start_time: null, end_time: null, review_status: 'DRAFT', data_flags: missing, criterion_id: null, points_value: null };
}
function sessionOptions(flags) {
  if(!Array.isArray(flags)||flags.some(flag=>String(flag.detail).includes('REVISION')))return [];
  const options=[],seen=new Set();
  for(const flag of flags.filter(flag=>String(flag.detail).includes('MULTIPLE_SESSIONS'))){
    for(const raw of Array.isArray(flag.values)?flag.values:[]){
      if(typeof raw!=='string'||raw.length>12000)continue;
      try{
        const item=JSON.parse(raw);if(item.kind!=='FIXED')continue;
        const one=key=>Array.isArray(item[key])&&item[key].length===1&&typeof item[key][0]==='string'?item[key][0]:'';
        const value={start:one('start_time'),end:one('end_time'),location:one('location')};
        if(!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value.start)||!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value.end)||validateEvent({title:'Buổi tham gia',...value}).length)continue;
        const key=JSON.stringify(value);if(!seen.has(key)){seen.add(key);options.push(value);}
      }catch{}
    }
  }
  return options.slice(0,200);
}
function reviewWarnings(flags) {
  const core=(Array.isArray(flags)?flags:[]).filter(flag=>['title','location','start_time','end_time'].includes(flag.field));
  const messages=[];
  for(const flag of core){
    const label={title:'tên hoạt động',start_time:'giờ bắt đầu',end_time:'giờ kết thúc',location:'địa điểm'}[flag.field];
    if(String(flag.detail).includes('REVISION'))messages.push('Bài có đổi lịch hoặc hoãn/hủy. Bạn cần đối chiếu lại.');
    else if(String(flag.detail).includes('MULTIPLE_SESSIONS'))messages.push('Có nhiều buổi tham gia. Hãy chọn một buổi để so lịch.');
    else if(String(flag.detail).includes('UNVERIFIED'))messages.push('AI chưa đối chiếu được '+label+' với nguyên văn bài đăng.');
    else if(String(flag.detail).includes('NOT_FIXED_SESSION'))messages.push('Chưa tách được lịch của một buổi cụ thể.');
    else if(String(flag.detail).includes('MANUAL_ENTRY'))messages.push('Bạn tự nhập '+label+' theo bài gốc.');
    else if(flag.status==='CONFLICT')messages.push('Có thông tin khác nhau về '+label+'. Hãy đối chiếu nguồn.');
    else messages.push('Chưa lấy được '+label+' từ bài đăng.');
  }
  return [...new Set(messages)];
}
if (typeof module !== 'undefined' && module.exports) module.exports = { toISO, toLocal, validateEvent, validSource, parseSaved, translateWarnings, resultReason, prepareInput, sessionOptions, reviewWarnings, extractionFailure, manualDraft };

if (typeof document !== 'undefined') document.addEventListener('DOMContentLoaded', () => {
  const $ = id => document.getElementById(id);
  const state = { busy: [], preferences: [], extraction: null, result: null, revision: 0, pending: false, mode: 'AUTO', sessions: [], previewUrl: '', selfPaced: false, participation: null, failedInput: null };
  const storageKey = 'campusquest.personal.v1';
  const text = (id, value) => { $(id).textContent = value; };
  const show = (id, value) => { $(id).hidden = !value; };
  const element = (tag, value, className) => { const node = document.createElement(tag); node.textContent = value; if (className) node.className = className; return node; };
  const list = (id, values) => { $(id).replaceChildren(); (Array.isArray(values) ? values : []).forEach(value => $(id).append(element('li', String(value)))); };
  const publish = () => window.dispatchEvent?.(new CustomEvent('nhip:state', { detail: state }));
  const notice = value => { text('storage-notice', value); show('storage-notice', true); };
  const error = value => { text('error', value); show('error', !!value); if (value) $('error').scrollIntoView?.({block:'center'}); };
  const stamp = value => { const local = toLocal(value) || value; return typeof local === 'string' && local.includes('T') ? local.slice(0,10).split('-').reverse().join('/') + ' ' + local.slice(11,16) : 'Chưa rõ'; };
  const eventValues = prefix => ({title: $(prefix+'-title').value.trim(), start: $(prefix+'-start').value, end: $(prefix+'-end').value, location: $(prefix+'-location').value.trim()});
  const save = () => { try { localStorage.setItem(storageKey, JSON.stringify({busy:state.busy,preferences:state.preferences})); } catch { notice('Không lưu được trên trình duyệt. Bạn vẫn dùng được trong phiên này.'); } };
  try {
    const raw = localStorage.getItem(storageKey) || localStorage.getItem('nhip-hoc.personal.v1');
    Object.assign(state, parseSaved(raw));
    if (raw) { try { const old = JSON.parse(raw); if (!old || old.busy?.length !== state.busy.length || old.preferences?.length !== state.preferences.length) notice('Một phần dữ liệu đã lưu không hợp lệ và được bỏ qua. Hãy rà soát lịch bận.'); } catch { notice('Không đọc được dữ liệu đã lưu. Hãy nhập và rà soát lại lịch bận.'); } }
  } catch { notice('Không đọc được bộ nhớ trình duyệt. Bạn vẫn dùng được trong phiên này.'); }
  const clearResult = (message = '') => { state.revision++; state.result = null; show('result-section',false); show('result-content',false); show('result-empty',true); text('result-empty',message); publish(); };
  const clearExtraction = () => { state.extraction = null; state.selfPaced=false; state.participation=null; text('participate-status',''); show('manual-entry',false); $('time-confirmed').checked = false; show('review-section',false); show('review-content',false); show('review-empty',true); show('source-unavailable',false); text('review-state','Bản nháp'); clearResult(); };
  const renderBusy = () => {
    $('busy-list').replaceChildren();
    state.busy.forEach(item => {
      const row = element('li','');
      if (item.participation_id) row.className='linked-busy';
      row.append(element('strong',item.title),element('p',stamp(item.start)+' → '+stamp(item.end)),element('p',item.location || 'Chưa rõ địa điểm'));
      if (item.participation_id) row.append(element('small','Hoạt động bạn tham gia · tự đồng bộ','linked-tag'));
      const remove = element('button',item.participation_id?'Bỏ tham gia':'Xóa khoảng bận'); remove.type='button'; remove.disabled=state.pending; remove.setAttribute('aria-label',(item.participation_id?'Bỏ tham gia ':'Xóa lịch bận ')+item.title);
      remove.addEventListener('click',()=>{
        if (item.participation_id) { if (!window.confirm('Bỏ tham gia “'+item.title.replace(/^✧ /,'')+'”? Hoạt động sẽ được gỡ khỏi Lịch bận.')) return; window.dispatchEvent(new CustomEvent('campusquest:participation-cancel',{detail:{id:item.participation_id}})); return; }
        if (!window.confirm('Xóa lịch bận “'+item.title+'”?')) return; state.busy=state.busy.filter(value=>value.id!==item.id); clearResult(); renderBusy(); save(); });
      row.append(remove); $('busy-list').append(row);
    });
    text('busy-count',String(state.busy.length)); show('busy-empty',!state.busy.length); publish();
  };
  window.addEventListener('campusquest:busy-sync', event => {
    if (typeof syncBusy !== 'function' || !Array.isArray(event.detail?.records)) return;
    const out = syncBusy(state.busy, event.detail.records);
    if (!out.changed) return;
    state.busy = out.busy; clearResult(); renderBusy(); save();
  });
  const updateIssues = () => { const values=eventValues('event'); list('review-issues',state.selfPaced ? [] : validateEvent(values)); };
  const setPending = (pending,message='Đang đọc…') => {
    state.pending=pending; text('processing-message',message); show('processing',pending);
    document.querySelectorAll('button').forEach(node=>{node.disabled=pending;});
    document.querySelectorAll('form input, form textarea').forEach(node=>{node.disabled=pending;});
    text('analyze-button',pending && message.includes('đọc') ? 'Đang đọc…' : 'Đọc thông báo →');
    if (location.protocol==='file:') { $('analyze-button').disabled=true; $('check-button').disabled=true; }
    $('main').setAttribute('aria-busy',String(pending)); publish();
  };
  const request = async (path,payload) => {
    if (location.protocol==='file:') throw new Error('Mở ứng dụng qua máy chủ cục bộ để sử dụng.');
    const controller = new AbortController(); const timer=setTimeout(()=>controller.abort(),170000);
    try {
      const response=await fetch(path,{method:payload===undefined?'GET':'POST',headers:payload===undefined?{}:{'Content-Type':'application/json'},...(payload===undefined?{}:{body:JSON.stringify(payload)}),signal:controller.signal});
      if (response.status === 429) throw new Error('Lượt đọc đang tạm giới hạn. Bạn thử lại sau nhé.');
      let data;try {data=await response.json();} catch {throw new Error('Máy chủ trả về dữ liệu không đọc được.');}
      if (!response.ok) throw new Error('Chưa xử lý được yêu cầu. Hãy kiểm tra dữ liệu và thử lại.');
      return data;
    } catch(err) {if(err.name==='AbortError') throw new Error('Quá thời gian chờ. Chưa tạo kết quả mới.'); if(err instanceof TypeError) throw new Error('Không kết nối được máy chủ cục bộ.'); throw err;} finally {clearTimeout(timer);}
  };
  const setMode = mode => { if(state.pending)return;state.previewUrl='';show('source-preview',false);state.mode=mode;clearExtraction();error('');publish(); };
  window.addEventListener('campusquest:import', event=>{
    if(state.pending)return;
    const item=event.detail;
    if(!item||(item.url&&!validSource(item.url)))return;
    if(typeof item.text==='string'&&item.text.trim()){
      setMode('TEXT');$('announcement').value=item.text;$('source-url').value=item.url||'';
    }else if(item.url){setMode('AUTO');$('announcement').value=item.url;$('source-url').value='';}
    else return;
    location.hash='assistant';publish();$('extract-form').requestSubmit();
  });
  ['announcement','source-url'].forEach(id=>$(id).addEventListener('input',()=>{if(id==='announcement')$('source-url').value=state.previewUrl;clearExtraction();}));
  $('paste-instead').addEventListener('click',()=>{
    const sourceUrl=state.previewUrl;
    setMode('TEXT');
    state.previewUrl=sourceUrl;
    $('source-url').value=sourceUrl;
    $('announcement').value='';
    $('announcement').focus();
    publish();
  });
  $('demo-button').addEventListener('click',()=>{
    setMode('TEXT'); const date=new Date(Date.now()+7*3600000+3*86400000).toISOString().slice(0,10).split('-').reverse().join('/');
    $('announcement').value='VÍ DỤ MINH HỌA — KHÔNG PHẢI THÔNG BÁO THẬT\nCùng tham gia Workshop AI — Từ ý tưởng đến ứng dụng vào ngày '+date+', từ 08:30 đến 11:00, tại Hội trường I, cơ sở Nguyễn Văn Cừ.\nMang laptop để thực hành nhé!';
    $('source-url').value=''; clearExtraction(); error(''); publish(); $('announcement').focus();
  });
  const renderReviewWarnings = () => {
    const flags = state.extraction?.data_flags || [];
    list('extract-warnings', reviewWarnings(state.selfPaced ? flags.filter(flag => flag.field === 'title' || String(flag.detail).includes('REVISION')) : flags));
  };
  const renderParticipation = (participation, sourceUrl) => {
    const labels = {quiz:'Trắc nghiệm', survey:'Khảo sát', assignment:'Bài thu hoạch', contest:'Cuộc thi trực tuyến'};
    const label = participation && labels[participation.kind];
    state.selfPaced = Boolean(label && participation.self_paced);
    show('participation-note', Boolean(label));
    show('event-time-fields', !state.selfPaced);
    show('event-location-label', !state.selfPaced);
    show('event-location', !state.selfPaced);
    show('time-confirmation', !state.selfPaced);
    show('review-actions', !state.selfPaced);
    if (!label) return;
    text('participation-title', label + (state.selfPaced ? ' · Tự chọn giờ làm' : ''));
    text('participation-deadline', participation.deadline ? (participation.kind === 'contest' ? 'Thời gian dự thi: ' : 'Hạn / thời gian làm: ') + participation.deadline : '');
    const details = [];
    if (participation.questions) details.push(participation.questions + ' câu');
    if (participation.duration_minutes) details.push(participation.duration_minutes + ' phút làm bài');
    text('participation-details', details.join(' · '));
    const hasSource = Boolean(sourceUrl && validSource(sourceUrl));
    if (hasSource) $('participation-source').href = sourceUrl;
    show('participation-source', hasSource);
    const actionUrl = participation.action_url;
    const hasAction = typeof actionUrl === 'string' && actionUrl.startsWith('https://') && validSource(actionUrl);
    if (hasAction) {
      $('participation-action').href = actionUrl;
      text('participation-action', participation.kind === 'contest' ? 'Mở link dự thi ↗' : 'Mở link làm bài ↗');
    }
    show('participation-action', hasAction);
  };
  $('reanalyze-button').addEventListener('click',()=>{if(!state.pending)$('extract-form').requestSubmit();});
  $('session-select').addEventListener('change',()=>{
    const selected=state.sessions[Number($('session-select').value)];
    if($('session-select').value===''||!selected||!state.extraction)return;
    $('event-start').value=selected.start;$('event-end').value=selected.end;$('event-location').value=selected.location;
    state.extraction.data_flags=state.extraction.data_flags.filter(flag=>!['start_time','end_time','location'].includes(flag.field));
    $('time-confirmed').checked=false;
    renderReviewWarnings();list('review-issues',[]);clearResult();text('review-state','Đã chọn buổi · Cần duyệt');
  });
  $('extract-form').addEventListener('submit',async event=>{
    event.preventDefault();if(state.pending)return;
    const raw=$('announcement').value;
    if([...raw].length>100000){clearExtraction();error('Thông báo tối đa 100.000 ký tự.');return;}
    const onlyUrl=/^https?:\/\//i.test(raw.trim())&&validSource(raw.trim());
    const prepared=state.mode==='TEXT'&&!onlyUrl?{mode:'TEXT',payload:raw,source_url:$('source-url').value||null}:prepareInput(raw);
    if(prepared.error){error(prepared.error);return;}
    if(!prepared.payload.trim()){error('Hãy dán toàn văn thông báo.');return;}
    if(prepared.mode==='TEXT'&&/^https?:\/\/\S+$/.test(prepared.payload.trim())){error('Hãy dán nội dung bài đăng, thay vì chỉ link.');return;}
    if(!prepared.source_url&&prepared.mode==='TEXT')prepared.source_url=$('source-url').value||null;
    if(!validSource(prepared.mode==='URL'?prepared.payload:(prepared.source_url||''))){error('Cần link http:// hoặc https:// hợp lệ.');return;}
    clearExtraction();state.previewUrl=prepared.source_url||'';show('source-preview',false);error('');const revision=state.revision;setPending(true,prepared.mode==='URL'?'Đang đọc nguồn và thông báo…':'Đang đọc thông báo…');
    try {
      const data=await request('/api/import',prepared);
      if(revision!==state.revision)return;
      if(!data||!['READY','INPUT_ERROR','FETCH_FAILED','EXTRACTION_FAILED'].includes(data.status))throw new Error('Phản hồi không hợp lệ. Chưa tạo bản nháp.');
      if (data.status === 'FETCH_FAILED' && data.source_preview) {
        const preview = data.source_preview;
        if (typeof preview.text !== 'string' || !preview.text.trim() || !preview.url || !validSource(preview.url)) {
          throw new Error('Bản đọc từ link chưa hợp lệ. Hãy dán toàn văn bài đăng.');
        }
        state.previewUrl = preview.url;
        $('announcement').value = preview.text;
        $('source-url').value = preview.url;
        $('source-preview-link').href = preview.url;
        show('source-preview', true);
        $('source-preview').scrollIntoView?.({block:'center'});
        return;
      }
      if (data.status === 'FETCH_FAILED' && prepared.mode === 'URL') {
        const url = prepared.payload;
        const host = new URL(url).hostname;
        const facebook = host === 'fb.watch' || host === 'facebook.com' || host.endsWith('.facebook.com');
        state.previewUrl = url;
        $('source-url').value = url;
        $('source-unavailable-link').href = url;
        text('api-route-status', data.message || 'Chưa đọc được toàn văn bài đăng.');
        text('source-unavailable-message', facebook
          ? 'Mở bài Facebook, bấm Xem thêm nếu có rồi sao chép toàn bộ nội dung vào đây.'
          : 'Mở bài gốc, sao chép nội dung rồi dán vào đây.');
        show('source-unavailable', true);
        $('source-unavailable').scrollIntoView?.({block:'center'});
        return;
      }
      if(data.status!=='READY'){
        text('api-route-status',data.message||'Chưa đọc được thông báo.');
        error(data.status==='EXTRACTION_FAILED'?extractionFailure(data.message):(data.message||'Chưa đọc được thông báo.'));
        if(data.status==='EXTRACTION_FAILED'){state.failedInput={raw:prepared.mode==='TEXT'?prepared.payload:'',url:prepared.mode==='URL'?prepared.payload:(prepared.source_url||null)};show('manual-entry',true);}
        return;
      }
      showDraft(data);
    } catch(err){error(err.message);} finally {state.mode='AUTO';setPending(false);}
  });
  function showDraft(data) {
      const a=data.activity, keys=['activity_id','title','source_text','source_url','location','start_time','end_time','review_status','data_flags','criterion_id','points_value'];
      if(!a||Object.keys(a).length!==11||keys.some(key=>!Object.hasOwn(a,key))||a.review_status!=='DRAFT'||!Array.isArray(a.data_flags)||typeof a.source_text!=='string')throw new Error('Bản nháp sai cấu trúc. Chưa xác nhận thông tin nào.');
      state.extraction=a;
      renderParticipation(data.participation, a.source_url);
      $('event-title').value=a.title||'';$('event-start').value=a.start_time||'';$('event-end').value=a.end_time||'';$('event-location').value=a.location||'';
      text('source-text',a.source_text);text('source-reference',a.source_url||'Nội dung bạn đã dán');
      renderReviewWarnings();
      state.sessions=sessionOptions(a.data_flags);$('session-select').replaceChildren();
      const initial=element('option','Chọn một buổi…');initial.value='';$('session-select').append(initial);
      state.sessions.forEach((item,index)=>{const option=element('option',stamp(item.start)+' → '+stamp(item.end)+(item.location?' · '+item.location:''));option.value=String(index);$('session-select').append(option);});
      show('session-choice',!state.selfPaced&&state.sessions.length>0);
      text('extraction-engine',data.reader==='manual'?'Bạn tự nhập thông tin theo bài gốc · Kiểm tra kỹ trước khi lưu':['structured','structured_fallback'].includes(data.reader)&&data.message?data.message:[a.title,a.start_time,a.end_time,a.location].some(Boolean)?'Thông tin đã được đọc · Bạn duyệt trước':'AI chưa lấy được thông tin chính. Bạn có thể đọc lại hoặc đối chiếu bài gốc.');
      $('evidence').replaceChildren();
      a.data_flags.filter(flag=>flag.detail.includes('raw[')).forEach(flag=>{$('evidence').append(element('dt',{title:'Tên',location:'Nơi',start_time:'Bắt đầu',end_time:'Kết thúc'}[flag.field]||flag.field),element('dd',flag.detail));});
      const points=[];if(a.points_value!==null)points.push('Nguồn ghi '+a.points_value+' điểm ĐRL');if(a.criterion_id!==null)points.push('tiêu chí '+a.criterion_id);
      text('points-note',points.join(' · '));show('points-note',!!points.length);
      $('time-confirmed').checked=false;list('review-issues',[]);text('review-state','Cần bạn duyệt');show('review-empty',false);show('review-section',true);show('review-content',true);
      updateParticipateButton();
      if(!$('assistant-view').hidden)$('review-section').scrollIntoView?.({block:'start'});
  }
  $('manual-entry').addEventListener('click',()=>{
    if(state.pending||!state.failedInput)return;
    const input=state.failedInput;error('');
    showDraft({status:'READY',reader:'manual',activity:manualDraft(input.raw||input.url||'',input.url)});
    show('manual-entry',false);$('event-title').focus();
  });
  const participationValues = () => {
    const values=eventValues('event');
    return {id:state.extraction.activity_id,title:values.title,location:values.location,source_url:state.extraction.source_url,
      start:state.selfPaced?null:toISO(values.start),end:state.selfPaced?null:toISO(values.end),
      deadline:state.selfPaced?($('participation-deadline').textContent||'').replace(/^[^:]*:\s*/,'')||null:null,
      source_points:Number.isInteger(state.extraction.points_value)?state.extraction.points_value:null};
  };
  function updateParticipateButton() {
    if(!state.extraction)return;
    const marked=window.campusquestParticipationIds?.().includes(state.extraction.activity_id);
    text('participate-button',marked?'↻ Cập nhật lịch tham gia':'♡ Tham gia & thêm vào lịch');
  }
  $('participate-button').addEventListener('click',()=>{
    if(state.pending||!state.extraction)return;error('');
    const values=eventValues('event');
    const issues=state.selfPaced?(values.title?[]:['Cần bổ sung tên hoạt động.']):validateEvent(values);
    if(issues.length){list('review-issues',issues);text('participate-status','Bổ sung thông tin còn thiếu rồi bấm lại nhé.');return;}
    if(!$('time-confirmed').checked&&!state.selfPaced&&!window.confirm('Bạn đã đối chiếu tên, giờ và địa điểm với bài gốc chưa? Bấm OK để xác nhận và thêm vào lịch.'))return;
    const detail=participationValues();
    window.dispatchEvent(new CustomEvent('campusquest:participate',{detail}));
    const outcome=detail.result;
    if(!outcome||outcome.error){text('participate-status',outcome?.error||'Chưa lưu được hoạt động tham gia.');return;}
    state.participation=outcome.record.id;
    text('participate-status',(outcome.updated?'Đã cập nhật':'Đã thêm')+(state.selfPaced?' vào danh sách tham gia. CampusQuest sẽ nhắc trong mục Đang theo dõi.':' vào Lịch bận và danh sách tham gia. Kết quả so với các lịch bận khác ở bên dưới.'));
    updateParticipateButton();
    if(!state.selfPaced){$('time-confirmed').checked=true;text('review-state','Đã đối chiếu · Đã tham gia');$('review-form').requestSubmit();}
  });
  ['event-title','event-start','event-end','event-location'].forEach(id=>$(id).addEventListener('input',()=>{
    $('time-confirmed').checked=false;
    const field={'event-title':'title','event-start':'start_time','event-end':'end_time','event-location':'location'}[id];
    if(state.extraction)state.extraction.data_flags=state.extraction.data_flags.filter(flag=>flag.field!==field);
    renderReviewWarnings();
    clearResult();updateIssues();text('review-state','Đã sửa · Cần duyệt');
  }));
  $('time-confirmed').addEventListener('change',()=>{clearResult();text('review-state',$('time-confirmed').checked?'Đã đối chiếu':'Cần bạn duyệt');});
  ['busy-title','busy-start','busy-end','busy-location'].forEach(id=>$(id).addEventListener('input',()=>{clearResult();}));
  $('busy-form').addEventListener('submit',event=>{
    event.preventDefault();if(state.pending)return;const values=eventValues('busy'),issues=validateEvent(values);if(state.busy.length>=300)issues.push('Tối đa 300 khoảng bận.');list('busy-errors',issues);if(issues.length)return;
    state.busy.push({id:typeof crypto.randomUUID==='function'?crypto.randomUUID():'busy-'+Date.now()+'-'+Math.random(),title:values.title,start:toISO(values.start),end:toISO(values.end),location:values.location});
    $('busy-form').reset();clearResult();renderBusy();save();
  });
  $('review-form').addEventListener('submit',async event=>{
    event.preventDefault();if(state.pending||!state.extraction||state.selfPaced)return;error('');clearResult();
    if(Object.values(eventValues('busy')).some(Boolean)){error('Bạn đang sửa lịch bận chưa được thêm. Hãy thêm khoảng bận hoặc xóa các ô nháp.');return;}
    const values=eventValues('event');if([values.title,values.location].some(value=>[...value].length>300)){error('Tên hoạt động và địa điểm tối đa 300 ký tự.');return;}
    const revision=state.revision;setPending(true,'Đang so lịch bận…');
    try {
      const activity={...state.extraction,title:values.title,location:values.location||null,start_time:values.start||null,end_time:values.end||null};
      const others=state.busy.filter(item=>item.participation_id!==state.extraction.activity_id);
      const data=await request('/api/review-check',{activity,confirmed:$('time-confirmed').checked,schedule_confirmed:others.length>0,busy:state.busy.filter(item=>item.participation_id!==state.extraction.activity_id).map(item=>({schedule_id:item.id,title:item.title,start_time:toLocal(item.start),end_time:toLocal(item.end),location:item.location}))});
      if(revision!==state.revision)return;
      if(!data||!['conflict','clear','insufficient'].includes(data.status))throw new Error('Kết quả so lịch không hợp lệ.');
      state.result=data;text('result-status',{conflict:'Có lịch trùng rồi',clear:'Không trùng lịch ♡',insufficient:'Cần kiểm tra thêm'}[data.status]);$('result-status').className='status-'+data.status;
      text('result-reason',data.reason||resultReason(data));list('check-warnings',[]);$('conflicts').replaceChildren();
      (Array.isArray(data.conflicts)?data.conflicts:[]).forEach(item=>{const row=element('li','');row.append(element('strong',item.reason||'Trùng lịch'),element('p','Khoảng trùng: '+stamp(item.overlap_start)+' → '+stamp(item.overlap_end)));$('conflicts').append(row);});
      list('trace',Array.isArray(data.trace)?data.trace:[]);show('conflict-actions',data.status==='conflict');text('preference','Lựa chọn chỉ ghi nhận; lịch bận vẫn được giữ.');show('result-empty',false);show('result-section',true);show('result-content',true);
      if(!$('assistant-view').hidden)$('result-section').scrollIntoView?.({block:'start'});
    } catch(err){error(err.message);} finally {setPending(false);}
  });
  document.querySelectorAll('[data-choice]').forEach(button=>button.addEventListener('click',()=>{if(state.result?.status!=='conflict')return;const values=eventValues('event');state.preferences.push({title:values.title,start:toISO(values.start),end:toISO(values.end),choice:button.dataset.choice});state.preferences=state.preferences.slice(-300);save();text('preference','Đã ghi nhận: '+button.dataset.choice+'. Lịch bận và kết quả trùng vẫn được giữ.');}));
  $('reset-data').addEventListener('click',()=>{if(!window.confirm('Xóa lịch bận và lựa chọn đã lưu trong trình duyệt này?'))return;state.busy=[];state.preferences=[];state.previewUrl='';show('source-preview',false);clearExtraction();$('extract-form').reset();$('review-form').reset();$('busy-form').reset();renderBusy();window.dispatchEvent?.(new Event('campusquest:reset'));try{localStorage.removeItem(storageKey);localStorage.removeItem('nhip-hoc.personal.v1');notice('Đã xóa dữ liệu đã lưu.');}catch{notice('Đã xóa phiên này nhưng trình duyệt không cho phép xóa bộ nhớ.');}});
  const refreshHealth=async()=>{try{const data=await request('/api/health');if(!data.ok)throw new Error();
    text('connection-status',data.ai?.available?'Đang sẵn sàng':'Cần kiểm tra kết nối');$('connection-dot').className='account-status-dot'+(data.ai?.available?' online':'');
    text('engine-status',data.ai?.available?(data.ai.provider==='gemini'?'Gemini · ':'Ollama · ')+data.ai.model:(data.ai?.reason||'AI chưa sẵn sàng'));
    text('api-route-status',data.ai?.fallback==='antigravity'?'Dự phòng: Antigravity'+(data.ai.last_route?' · Lần gần nhất: '+data.ai.last_route:''):'');
    text('ai-data-note',data.ai?.processing==='cloud'?'Nội dung thông báo gửi tới Google để đọc. Tác vụ đọc link và trích xuất dự phòng có thể được lưu tại Google. Lịch bận được so trên backend và không gửi tới Google.':'AI xử lý trên máy. Lịch bận và bài theo dõi lưu trên trình duyệt.');
  }catch{text('connection-status','Chưa kết nối');$('connection-dot').className='account-status-dot';text('engine-status','Mở lại máy chủ để sử dụng.');}};
  $('refresh-health').addEventListener('click',refreshHealth);renderBusy();setPending(false);
  if(location.protocol==='file:'){show('file-notice',true);text('connection-status','Đang mở file');}else refreshHealth();
});
