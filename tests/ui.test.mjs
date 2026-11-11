import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { existsSync, readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
const require = createRequire(import.meta.url);
const ui = existsSync(new URL('../web/app.js', import.meta.url)) ? require('../web/app.js') : {};

// Minimal DOM adapter: executes the real controller without adding dependencies.
function mount({ saved = null, storageThrows = false } = {}) {
  const nodes = new Map();
  const html = readFileSync(new URL('../web/index.html', import.meta.url), 'utf8');
  class Node {
    constructor(id = '') { this.id = id; this.value = ''; this.checked = false; this.disabled = false; this.hidden = false; this.textContent = ''; this.children = []; this.listeners = {}; this.dataset = {}; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async fire(type) { for (const fn of this.listeners[type] || []) await fn({ preventDefault() {} }); }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    setAttribute(key, value) { this[key] = value; }
    focus() {}
    reset() { const prefix = this.id.replace('-form', ''); for (const n of nodes.values()) if (n.id.startsWith(prefix + '-')) { n.value = ''; n.checked = false; } }
  }
  for (const match of html.matchAll(/id="([^"]+)"/g)) nodes.set(match[1], new Node(match[1]));
  const choices = ['Giữ hoạt động', 'Giữ lịch bận', 'Xử lý sau'].map(choice => { const n = new Node(); n.dataset.choice = choice; return n; });
  const calls = [], writes = []; let start;
  const document = { getElementById: id => nodes.get(id), createElement: () => new Node(), addEventListener: (_, fn) => { start = fn; }, querySelectorAll: selector => selector === '[data-choice]' ? choices : [...nodes.values(), ...choices] };
  const storage = { getItem: () => { if (storageThrows) throw Error('blocked'); return saved; }, setItem: (_, value) => { if (storageThrows) throw Error('blocked'); writes.push(JSON.parse(value)); }, removeItem: () => { if (storageThrows) throw Error('blocked'); writes.push(null); } };
  const fetch = (path, options) => path === '/api/health' ? Promise.resolve({ ok: true, json: async () => ({ ok: true, ai: { available: false } }) }) : new Promise(resolve => calls.push({ path, payload: options.body && JSON.parse(options.body), respond: data => resolve({ ok: true, json: async () => data }) }));
  runInNewContext(readFileSync(new URL('../web/app.js', import.meta.url), 'utf8'), { document, location: { protocol: 'http:' }, window: { addEventListener() {}, confirm: () => true }, localStorage: storage, fetch, crypto: { randomUUID: () => String(Math.random()) }, URL, AbortController, setTimeout, clearTimeout });
  start();
  const fill = (prefix, values) => Object.entries(values).forEach(([key, value]) => { nodes.get(prefix + '-' + key).value = value; });
  return { get: id => nodes.get(id), fill, calls, writes, choices };
}
const event = { title: 'Workshop', start: '2026-11-08T07:30', end: '2026-11-08T11:00', location: '' };
const savedBusy = { id:'busy-1', title:'Lịch học', start:ui.toISO(event.start), end:ui.toISO(event.end), location:'' };
async function extract(app) {
  app.get('announcement').value = 'Thông báo thử nghiệm';
  const pending = app.get('extract-form').fire('submit');
  app.calls.at(-1).respond({status:'READY',activity:{activity_id:'DRAFT-test',title:event.title,source_text:'Thông báo thử nghiệm',source_url:null,location:event.location,start_time:event.start,end_time:event.end,review_status:'DRAFT',data_flags:[],criterion_id:null,points_value:null},message:'Review'});
  await pending;
}

 test('an unsaved busy draft blocks a supposedly complete schedule check', async () => {
  const app = mount(); await extract(app);
  app.fill('busy', { ...event, title: 'Chưa thêm' });
  await app.get('busy-title').fire('input');
  app.get('time-confirmed').checked = true;
  const pending = app.get('review-form').fire('submit');
  const count = app.calls.length;
  if (count > 1) app.calls.at(-1).respond({ status: 'clear', trace: [] });
  await pending;
  assert.equal(count, 1);
  assert.match(app.get('error').textContent, /chưa.*thêm|đang sửa/i);
});

test('busy entry count cannot exceed the backend limit', async () => {
  const busy = Array.from({ length: 300 }, (_, i) => ({ id: String(i), ...event, start: ui.toISO(event.start), end: ui.toISO(event.end) }));
  const app = mount({ saved: JSON.stringify({ busy, preferences: [] }) });
  app.fill('busy', event); await app.get('busy-form').fire('submit');
  assert.equal(app.get('busy-count').textContent, '300');
  assert.match(app.get('busy-errors').children[0].textContent, /300/);
});

test('HTML limits and precision agree with backend fields', () => {
  const html = readFileSync(new URL('../web/index.html', import.meta.url), 'utf8');
  for (const id of ['event-title', 'busy-title', 'event-location', 'busy-location']) assert.match(html.match(new RegExp('<input[^>]*id="' + id + '"[^>]*>'))[0], /maxlength="300"/);
  assert.match(html.match(/<textarea[^>]*id="announcement"[^>]*>/)[0], /maxlength="100000"/);
  assert.match(html.match(/<input[^>]*id="source-url"[^>]*>/)[0], /maxlength="2048"/);
  for (const id of ['event-start', 'event-end', 'busy-start', 'busy-end']) assert.match(html.match(new RegExp('<input[^>]*id="' + id + '"[^>]*>'))[0], /step="60"/);
});

test('runtime preferences retain only the latest 300 choices', async () => {
  const preference = { title: event.title, start: ui.toISO(event.start), end: ui.toISO(event.end), choice: 'Xử lý sau' };
  const app = mount({ saved: JSON.stringify({ busy: [savedBusy], preferences: Array(300).fill(preference) }) }); await extract(app);
  app.get('time-confirmed').checked = true;
  const pending = app.get('review-form').fire('submit'); app.calls.at(-1).respond({ status: 'conflict', conflicts: [], trace: [] }); await pending;
  await app.choices[0].fire('click');
  assert.equal(app.writes.at(-1).preferences.length, 300);
  assert.equal(app.writes.at(-1).preferences.at(-1).choice, 'Giữ hoạt động');
});

test('datetime controls match Frame 5 minute precision', () => {
  const html = readFileSync(new URL('../web/index.html', import.meta.url), 'utf8');
  for (const id of ['event-start', 'event-end', 'busy-start', 'busy-end']) assert.match(html.match(new RegExp('<input[^>]*id="' + id + '"[^>]*>'))[0], /type="datetime-local"/);
});

test('equal timestamps with different fractional precision are not a positive interval', () => {
  assert.ok(ui.validateEvent({ ...event, start: '2026-11-08T07:30:00.1', end: '2026-11-08T07:30:00.10' }).some(x => x.includes('sau')));
});

test('an empty schedule is never submitted as confirmed', async () => {
  const app = mount(); await extract(app); app.get('time-confirmed').checked = true;
  const pending = app.get('review-form').fire('submit');
  assert.equal(app.calls.at(-1).payload.schedule_confirmed, false);
  app.calls.at(-1).respond({status:'insufficient',reason:'Chưa có lịch bận để đối chiếu.'});
  await pending;
  assert.equal(app.get('result-reason').textContent,'Chưa có lịch bận để đối chiếu.');
});

test('overlong corrected fields never reach the backend', async () => {
  const app = mount(); await extract(app); app.get('event-title').value = 'x'.repeat(301);
  const pending = app.get('review-form').fire('submit'); const count = app.calls.length;
  if (count > 1) app.calls.at(-1).respond({ status: 'insufficient' }); await pending;
  assert.equal(count, 1); assert.match(app.get('error').textContent, /300/);
});

test('source edits discard an in-flight extraction and restore controls', async () => {
  const app = mount(); app.get('announcement').value = 'Nguồn A';
  const pending = app.get('extract-form').fire('submit');
  assert.equal(app.get('announcement').disabled, true);
  app.get('announcement').value = 'Nguồn B'; await app.get('announcement').fire('input');
  app.calls[0].respond({ engine: 'rules', ...event }); await pending;
  assert.equal(app.get('review-content').hidden, true);
  assert.equal(app.get('announcement').disabled, false);
});

test('event edits discard an in-flight check and revoke confirmation', async () => {
  const app = mount({saved:JSON.stringify({busy:[savedBusy],preferences:[]})}); await extract(app); app.get('time-confirmed').checked = true;
  const pending = app.get('review-form').fire('submit');
  assert.equal(app.calls.at(-1).payload.schedule_confirmed, true);
  assert.equal(app.calls.at(-1).payload.activity.start_time, '2026-11-08T07:30');
  app.get('event-end').value = '2026-11-08T12:00'; await app.get('event-end').fire('input');
  app.calls.at(-1).respond({ status: 'clear' }); await pending;
  assert.equal(app.get('result-content').hidden, true);
  assert.equal(app.get('time-confirmed').checked, false);
});

test('blocked storage permits adding and clearing session data', async () => {
  const app = mount({ storageThrows: true }); app.fill('busy', event); await app.get('busy-form').fire('submit');
  assert.equal(app.get('busy-count').textContent, '1');
  await app.get('reset-data').fire('click'); assert.equal(app.get('busy-count').textContent, '0');
  assert.match(app.get('storage-notice').textContent, /không cho phép xóa/);
});

test('removing the last busy interval clears the previous comparison', async () => {
  const app = mount({saved:JSON.stringify({busy:[savedBusy],preferences:[]})}); await extract(app);
  app.get('time-confirmed').checked = true;
  const pending = app.get('review-form').fire('submit');
  app.calls.at(-1).respond({status:'clear'}); await pending;
  assert.equal(app.get('result-content').hidden,false);
  await app.get('busy-list').children[0].children.at(-1).fire('click');
  assert.equal(app.get('busy-count').textContent,'0');
  assert.equal(app.get('result-content').hidden,true);
});

test('invalid preference entries trigger a storage recovery notice', () => {
  const app = mount({ saved: JSON.stringify({ busy: [], preferences: [{ title: 'Bad', choice: 'Giữ hoạt động', start: 'bad', end: 'bad' }] }) });
  assert.equal(app.get('storage-notice').hidden, false);
  assert.match(app.get('storage-notice').textContent, /không hợp lệ/);
});

test('oversized announcements do not start an extraction request', async () => {
  const app = mount(); app.get('announcement').value = 'x'.repeat(100001);
  const pending = app.get('extract-form').fire('submit'); const count = app.calls.length;
  if (count) app.calls.at(-1).respond({ engine: 'rules' }); await pending;
  assert.equal(count, 0); assert.match(app.get('error').textContent, /100.?000/);
});

test('composer accepts a source URL and preserves the full pasted announcement', () => {
  assert.equal(ui.prepareInput('https://ctsv.hcmus.edu.vn/news/workshop').mode, 'URL');
  const text = 'Tham gia Workshop ngày 20/11/2026. Đăng ký https://forms.gle/test';
  assert.deepEqual(ui.prepareInput(text), {mode:'TEXT',payload:text,source_url:null});
  assert.equal(ui.prepareInput('Đọc giúp mình bài này https://www.facebook.com/share/p/abc/').mode, 'URL');
  assert.ok(ui.prepareInput('https://forms.gle/test').error);
});

test('local Vietnam datetime converts to an explicit +07:00 ISO value, never host timezone', () => {
  assert.equal(typeof ui.toISO, 'function');
  assert.equal(ui.toISO('2026-11-08T07:30'), '2026-11-08T07:30:00+07:00');
  assert.equal(ui.toISO(''), null);
  assert.equal(ui.toISO('2026-02-30T07:30'), null);
  assert.equal(ui.toISO('2026-13-08T07:30'), null);
  assert.equal(ui.toISO('2026-11-08T24:00'), null);
  assert.equal(ui.toISO('2026-11-08'), null);
  assert.equal(ui.toISO('2026-11-08T07:30Z'), null);
  assert.equal(ui.toISO('2028-02-29T00:00'), '2028-02-29T00:00:00+07:00');
});

test('saved schedules are defensive: malformed, wrong shape and invalid times never enter state', () => {
  assert.equal(typeof ui.parseSaved, 'function');
  assert.deepEqual(ui.parseSaved('{oops'), { busy: [], preferences: [] });
  assert.deepEqual(ui.parseSaved('null'), { busy: [], preferences: [] });
  const first = { id: 'b', title: 'B', start: '2026-11-08T07:30:00+07:00', end: '2026-11-08T11:00:00+07:00', location: '' };
  const second = { ...first, id: 'a', title: 'A' };
  assert.deepEqual(ui.parseSaved(JSON.stringify({ busy: [first, {}, second, { ...first, id: 'x', end: 'invalid' }], preferences: [] })).busy, [first, second]);
  assert.deepEqual(ui.parseSaved(JSON.stringify({ busy: 'bad', preferences: 'bad' })), { busy: [], preferences: [] });
});

test('API timestamps display in Vietnam even when the timestamp uses UTC', () => {
  assert.equal(typeof ui.toLocal, 'function');
  assert.equal(ui.toLocal('2026-11-08T00:30:00Z'), '2026-11-08T07:30');
  assert.equal(ui.toLocal('2026-11-08T07:30:00+07:00'), '2026-11-08T07:30');
  assert.equal(ui.toLocal(null), '');
  assert.equal(ui.toLocal('not a date'), '');
});

test('timestamps preserve seconds and fractions and reject calendar rollover', () => {
  assert.equal(ui.toLocal('2026-11-08T00:30:45.123456Z'), '2026-11-08T07:30:45.123456');
  assert.equal(ui.toISO('2026-11-08T07:30:45.123456'), '2026-11-08T07:30:45.123456+07:00');
  assert.equal(ui.toLocal('2026-02-30T07:30:00+07:00'), '');
  assert.equal(ui.toLocal('2026-11-08T07:30:00+24:00'), '');
  assert.equal(ui.toISO('2026-11-08T07:30:60'), null);
});

test('stored personal data is bounded and strips invalid preference values', () => {
  const busy = { id: 'b', title: 'B', start: '2026-11-08T07:30:00+07:00', end: '2026-11-08T11:00:00+07:00', location: '' };
  const preference = { title: 'B', start: busy.start, end: busy.end, choice: 'Giữ hoạt động' };
  const saved = ui.parseSaved(JSON.stringify({ busy: Array.from({ length: 350 }, (_, i) => ({ ...busy, id: String(i) })), preferences: Array(350).fill(preference) }));
  assert.equal(saved.busy.length, 300);
  assert.equal(saved.preferences.length, 300);
  assert.deepEqual(ui.parseSaved(JSON.stringify({ busy: [{ ...busy, title: 'x'.repeat(301) }, { ...busy, location: 'x'.repeat(301) }], preferences: [{ ...preference, title: 'x'.repeat(301) }, { ...preference, start: 'no' }] })), { busy: [], preferences: [] });
  assert.deepEqual(ui.validateEvent({ title: 42, start: '', end: '' }).length > 0, true);
  assert.ok(ui.validateEvent({ title: 'x'.repeat(301), start: '2026-11-08T07:30', end: '2026-11-08T11:00', location: '' }).length);
});

test('optional source URL permits only complete HTTP(S) addresses', () => {
  assert.equal(typeof ui.validSource, 'function');
  for (const value of ['', 'https://example.com/a?q=x', 'http://localhost:8765']) assert.equal(ui.validSource(value), true);
  for (const value of ['javascript:alert(1)', 'file:///x', 'https://', 'example.com', 'https://user:pass@example.com', 'https://exam ple.com', 'https://example.com/a b', 'https://example.com:' + '9'.repeat(7), 'https://example.com/' + 'x'.repeat(2048)]) assert.equal(ui.validSource(value), false);
});

test('review validation rejects missing or reversed time but permits an unknown location', () => {
  assert.equal(typeof ui.validateEvent, 'function');
  const valid = { title: 'Workshop', start: '2026-11-08T07:30', end: '2026-11-08T11:00', location: '' };
  assert.deepEqual(ui.validateEvent(valid), []);
  assert.ok(ui.validateEvent({ ...valid, title: '  ' }).some(x => x.includes('tên')));
  assert.ok(ui.validateEvent({ ...valid, start: '' }).some(x => x.includes('bắt đầu')));
  assert.ok(ui.validateEvent({ ...valid, end: '' }).some(x => x.includes('kết thúc')));
  assert.ok(ui.validateEvent({ ...valid, end: valid.start }).some(x => x.includes('sau')));
  assert.ok(ui.validateEvent({ ...valid, end: '2026-11-07T11:00' }).some(x => x.includes('sau')));
});


test('Antigravity link preview requires review and stays attached after text edits', async () => {
  const app = mount();
  const url = 'https://example.com/public-post';
  app.get('announcement').value = url;
  const readLink = app.get('extract-form').fire('submit');
  app.calls.at(-1).respond({status:'FETCH_FAILED',activity:null,source_preview:{url,text:'Thông báo bài trắc nghiệm'}});
  await readLink;
  assert.equal(app.get('review-section').hidden,true);
  assert.equal(app.get('source-preview').hidden,false);
  assert.equal(app.calls.length,1);
  app.get('announcement').value += '\nHạn nộp: 20/11/2026';
  await app.get('announcement').fire('input');
  const readText = app.get('extract-form').fire('submit');
  assert.equal(app.calls.at(-1).payload.mode,'TEXT');
  assert.equal(app.calls.at(-1).payload.source_url,url);
  app.calls.at(-1).respond({status:'EXTRACTION_FAILED'}); await readText;
});

test('an unreadable Facebook post shows paste guidance and preserves the original source', async () => {
  const app = mount();
  const url = 'https://web.facebook.com/osa.hcmus/posts/pfbidExample';
  app.get('announcement').value = url;
  const attempt = app.get('extract-form').fire('submit');
  app.calls.at(-1).respond({status:'FETCH_FAILED',activity:null});
  await attempt;
  assert.equal(app.get('error').hidden,true);
  assert.equal(app.get('source-unavailable').hidden,false);
  assert.equal(app.get('source-unavailable-link').href,url);
  assert.match(app.get('source-unavailable-message').textContent,/Xem thêm/);
  await app.get('paste-instead').fire('click');
  assert.equal(app.get('announcement').value,'');
  app.get('announcement').value = 'Nội dung bài Facebook đã sao chép';
  await app.get('announcement').fire('input');
  const read = app.get('extract-form').fire('submit');
  assert.equal(app.calls.at(-1).payload.mode,'TEXT');
  assert.equal(app.calls.at(-1).payload.source_url,url);
  app.calls.at(-1).respond({status:'EXTRACTION_FAILED'});
  await read;
});

test('a self-paced quiz renders its deadline without event time controls', async () => {
  const app = mount();
  app.get('announcement').value = 'Bài trắc nghiệm';
  const pending = app.get('extract-form').fire('submit');
  app.calls.at(-1).respond({status:'READY',activity:{activity_id:'DRAFT-quiz',title:'Bài trắc nghiệm',source_text:'Bài trắc nghiệm',source_url:null,location:null,start_time:null,end_time:null,review_status:'DRAFT',data_flags:[],criterion_id:null,points_value:null},participation:{kind:'quiz',self_paced:true,deadline:'20/11/2026',questions:10,duration_minutes:15}});
  await pending;
  assert.equal(app.get('participation-note').hidden,false);
  assert.match(app.get('participation-deadline').textContent,/20\/11\/2026/);
  assert.equal(app.get('event-time-fields').hidden,true);
  assert.equal(app.get('event-location').hidden,true);
  assert.equal(app.get('review-actions').hidden,true);
});

test('an online contest displays its participation window and uses the exam link as an action', async () => {
  const app = mount();
  const url = 'https://azota.vn/de-thi/example';
  const title = 'Cuộc thi trực tuyến tìm hiểu pháp luật';
  app.get('announcement').value = title;
  const pending = app.get('extract-form').fire('submit');
  app.calls.at(-1).respond({status:'READY',activity:{activity_id:'DRAFT-contest',title,source_text:title,source_url:null,location:null,start_time:null,end_time:null,review_status:'DRAFT',data_flags:[{field:'location',detail:'NOT_IN_SOURCE'}],criterion_id:null,points_value:null},participation:{kind:'contest',self_paced:true,deadline:'Từ 09 giờ 00 ngày 09/11/2026 đến hết ngày 13/11/2026.',action_url:url}});
  await pending;
  assert.match(app.get('participation-deadline').textContent,/Thời gian dự thi: .*13\/11\/2026/);
  assert.equal(app.get('participation-action').href,url);
  assert.equal(app.get('participation-source').hidden,true);
  assert.equal(app.get('extract-warnings').children.length,0);
  assert.equal(app.get('event-time-fields').hidden,true);
});
