import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
const require = createRequire(import.meta.url);
const tracker = require('../web/tracker.js');
const ui = require('../web/app.js');

const NOW = new Date('2026-11-12T01:10:00Z'); // 08:10 giờ Việt Nam
const record = (extra = {}) => tracker.participationRecord({ id: 'DRAFT-1', title: 'Hiến máu nhân đạo', start: '2026-11-20T08:00:00+07:00', end: '2026-11-20T11:00:00+07:00', location: 'Nhà thi đấu', source_url: 'https://ctsv.hcmus.edu.vn/news/a', ...extra }, NOW).record;

test('participation record validates title, interval and links', () => {
  assert.equal(record().status, 'planned');
  assert.equal(tracker.participationRecord({ id: 'x', title: '  ' }).error, 'Cần tên hoạt động.');
  assert.match(tracker.participationRecord({ id: 'x', title: 'A', start: '2026-11-20T08:00:00+07:00' }).error, /đủ giờ/);
  assert.match(tracker.participationRecord({ id: 'x', title: 'A', start: '2026-11-20T08:00:00+07:00', end: '2026-11-20T07:00:00+07:00' }).error, /sau giờ bắt đầu/);
  assert.equal(record({ source_url: 'javascript:alert(1)' }).source_url, null);
  assert.equal(record({ source_url: 'http://example.com' }).source_url, null);
  const selfPaced = tracker.participationRecord({ id: 'q', title: 'Trắc nghiệm ATGT', deadline: '23:59 ngày 30/11/2026' }).record;
  assert.equal(selfPaced.start, null);
  assert.equal(tracker.participationStatus(selfPaced, NOW), 'open');
});

test('status follows the clock automatically', () => {
  const item = record();
  assert.equal(tracker.participationStatus(item, NOW), 'upcoming');
  assert.equal(tracker.participationStatus(item, new Date('2026-11-20T02:00:00Z')), 'ongoing');
  assert.equal(tracker.participationStatus(item, new Date('2026-11-20T04:00:00Z')), 'awaiting'); // [start, end)
  assert.equal(tracker.participationStatus({ ...item, status: 'attended' }, NOW), 'attended');
  assert.equal(tracker.participationStatus({ ...item, status: 'cancelled' }, NOW), 'cancelled');
});

test('stored participations are validated, deduplicated and bounded', () => {
  const raw = JSON.stringify([record(), record(), { id: 'bad' }, record({ id: 'DRAFT-2', drl: { criterion_id: '4.2', attrs: { role: 'btc', evil: { a: 1 } } } })]);
  const parsed = tracker.parseParticipations(raw);
  assert.deepEqual(parsed.map(item => item.id), ['DRAFT-1', 'DRAFT-2']);
  assert.deepEqual(parsed[1].drl.attrs, { role: 'btc' });
  assert.deepEqual(tracker.parseParticipations('{oops'), []);
  assert.deepEqual(tracker.parseParticipations(null), []);
});

test('upsert keeps one record per activity and remembers the chosen criterion', () => {
  const first = record({ drl: { criterion_id: '4.2' } });
  const moved = record({ start: '2026-11-21T08:00:00+07:00', end: '2026-11-21T10:00:00+07:00' });
  const list = tracker.upsertParticipation([first], moved);
  assert.equal(list.length, 1);
  assert.equal(list[0].start, '2026-11-21T08:00:00+07:00');
  assert.equal(list[0].drl.criterion_id, '4.2');
  const revived = tracker.upsertParticipation([{ ...first, status: 'cancelled' }], moved);
  assert.equal(revived[0].status, 'planned');
});

test('calendar sync adds, updates and removes only linked busy entries', () => {
  const own = { id: 'b1', title: 'Học Giải tích', start: '2026-11-20T07:30:00+07:00', end: '2026-11-20T09:30:00+07:00', location: '' };
  let out = tracker.syncBusy([own], [record()]);
  assert.equal(out.changed, true);
  assert.equal(out.busy.length, 2);
  assert.deepEqual(out.busy[0], own);
  assert.equal(out.busy[1].participation_id, 'DRAFT-1');
  assert.equal(out.busy[1].title, '✧ Hiến máu nhân đạo');
  assert.equal(tracker.syncBusy(out.busy, [record()]).changed, false);
  const moved = record({ end: '2026-11-20T12:00:00+07:00' });
  out = tracker.syncBusy(out.busy, [moved]);
  assert.equal(out.busy[1].end, '2026-11-20T12:00:00+07:00');
  out = tracker.syncBusy(out.busy, [{ ...moved, status: 'cancelled' }]);
  assert.deepEqual(out.busy, [own]);
  // Hoạt động tự chọn giờ làm không chiếm Lịch bận.
  assert.equal(tracker.syncBusy([], [tracker.participationRecord({ id: 'q', title: 'Khảo sát' }).record]).busy.length, 0);
});

test('ICS export is valid RFC 5545 text with UTC times, escaping and folding', () => {
  const long = record({ title: 'Hội thảo; "AI, dữ liệu" và ứng dụng\nphần 2 — '.repeat(4) });
  const ics = tracker.buildICS([long, record({ id: 'gone', status: 'cancelled' })], NOW);
  assert.ok(ics.startsWith('BEGIN:VCALENDAR\r\n'));
  assert.ok(ics.endsWith('END:VCALENDAR\r\n'));
  assert.equal((ics.match(/BEGIN:VEVENT/g) || []).length, 1);
  assert.match(ics, /DTSTART:20261120T010000Z\r\n/);
  assert.match(ics, /DTEND:20261120T040000Z\r\n/);
  assert.match(ics, /TRIGGER:-PT1H/);
  const unfolded = ics.replace(/\r\n /g, '');
  assert.match(unfolded, /SUMMARY:Hội thảo\\; "AI\\, dữ liệu" và ứng dụng\\nphần 2/);
  for (const line of ics.split('\r\n')) assert.ok(new TextEncoder().encode(line).length <= 75, line);
  assert.ok(!/\n(?!\s)/.test(ics.replace(/\r\n/g, '')), 'chỉ dùng CRLF');
});

test('criterion suggestions are conservative and rule-set aware', () => {
  assert.equal(tracker.suggestCriterion('Ngày hội Hiến máu Giọt hồng'), '4.2');
  assert.equal(tracker.suggestCriterion('Chiến dịch Mùa hè xanh 2026'), '4.3');
  assert.equal(tracker.suggestCriterion('Chiến dịch Mùa hè xanh 2026', 'HCMUS_DRAFT_2026'), '3.b');
  assert.equal(tracker.suggestCriterion('Workshop Kỹ năng viết CV'), '1.9');
  assert.equal(tracker.suggestCriterion('Cuộc thi Olympic Tin học'), null);
});

test('ĐRL payload maps records to the shared Activity contract', () => {
  const profile = tracker.parseDrlProfile(JSON.stringify({ rule_set: 'HCMUS_2020_QD1028', scores: { 1: 20, 2: 15, 3: 10, 4: 20, 5: 5 }, penalty: 3, window_start: '2026-09-07' }));
  assert.equal(profile.penalty, 0); // điểm trừ dương bị bỏ qua
  assert.equal(tracker.totalOf(profile), 70);
  const items = [record({ drl: { criterion_id: '4.2' } }), record({ id: 'gone', status: 'missed' }), record({ id: 'pts', source_points: 8, drl: { criterion_id: '3.b' } })];
  const payload = tracker.drlPlanPayload(profile, items);
  assert.equal(payload.planning, true);
  assert.deepEqual(payload.activities.map(item => item.id), ['DRAFT-1', 'pts']);
  assert.deepEqual(payload.activities[0], { id: 'DRAFT-1', name: 'Hiến máu nhân đạo', criterion_id: '4.2', date: '2026-11-20', attrs: {}, points: null, achievement_key: null, evidence: [], activity_type: 'normal' });
  assert.equal(payload.activities[1].points, 8);
  assert.deepEqual(payload.profile.counted_once, []);
});

test('extraction failures explain the reason and offer manual entry', () => {
  assert.match(ui.extractionFailure('Không kết nối được Gemini trong thời gian chờ.'), /Không kết nối được Gemini.*tự nhập/);
  assert.match(ui.extractionFailure('Lượt đọc tạm thời đã hết.'), /tạm giới hạn/);
  const draft = ui.manualDraft('Thông báo', null);
  assert.equal(Object.keys(draft).length, 11);
  assert.match(draft.activity_id, /^MANUAL-[0-9a-f]{8}-/);
  assert.equal(draft.activity_id, ui.manualDraft('Thông báo', null).activity_id);
  assert.notEqual(draft.activity_id, ui.manualDraft('Thông báo khác', null).activity_id);
  assert.deepEqual(ui.reviewWarnings(draft.data_flags), ['Bạn tự nhập tên hoạt động theo bài gốc.', 'Bạn tự nhập địa điểm theo bài gốc.', 'Bạn tự nhập giờ bắt đầu theo bài gốc.', 'Bạn tự nhập giờ kết thúc theo bài gốc.']);
  const saved = ui.parseSaved(JSON.stringify({ busy: [{ id: 'p', title: '✧ A', start: '2026-11-20T08:00:00+07:00', end: '2026-11-20T09:00:00+07:00', location: '', participation_id: 'DRAFT-1' }] }));
  assert.equal(saved.busy[0].participation_id, 'DRAFT-1');
});

// Chạy app.js + tracker.js thật trên DOM tối giản để kiểm tra cả luồng.
function mount() {
  const html = readFileSync(new URL('../web/index.html', import.meta.url), 'utf8');
  const nodes = new Map(), store = new Map(), listeners = {}, starts = [], calls = [];
  class Node {
    constructor(id = '') { this.id = id; this.value = ''; this.checked = false; this.disabled = false; this.hidden = false; this.textContent = ''; this.children = []; this.listeners = {}; this.dataset = {}; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async fire(type) { for (const fn of this.listeners[type] || []) await fn({ preventDefault() {} }); }
    requestSubmit() { return this.fire('submit'); }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    setAttribute(key, value) { this[key] = value; }
    focus() {} remove() {} click() {}
    reset() { const prefix = this.id.replace('-form', ''); for (const n of nodes.values()) if (n.id.startsWith(prefix + '-')) { n.value = ''; n.checked = false; } }
  }
  for (const match of html.matchAll(/id="([^"]+)"/g)) nodes.set(match[1], new Node(match[1]));
  nodes.get('assistant-view').hidden = false;
  const window = {
    addEventListener: (type, fn) => (listeners[type] ||= []).push(fn),
    dispatchEvent: event => { for (const fn of listeners[event.type] || []) fn(event); return true; },
    confirm: () => true,
  };
  class CustomEvent { constructor(type, init) { this.type = type; this.detail = init?.detail; } }
  const document = { getElementById: id => nodes.get(id), createElement: () => new Node(), body: new Node(), addEventListener: (type, fn) => { if (type === 'DOMContentLoaded') starts.push(fn); }, querySelectorAll: () => [] };
  const localStorage = { getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value), removeItem: key => store.delete(key) };
  const catalog = { rule_set: 'HCMUS_2020_QD1028', caps: { 1: 30, 2: 20, 3: 25, 4: 25, 5: 30 }, muc_names: {}, declared_pattern: null, criteria: [{ id: '4.2', muc: 4, name: 'Hiến máu', kind: 'fixed', points: 10, once: false, best: false, attrs: [] }] };
  const fetch = (path, options = {}) => {
    if (path === '/api/health') return Promise.resolve({ ok: true, json: async () => ({ ok: true, ai: { available: true } }) });
    if (path.startsWith('/api/drl/rules')) return Promise.resolve({ ok: true, json: async () => catalog });
    return new Promise(resolve => calls.push({ path, payload: options.body && JSON.parse(options.body), respond: data => resolve({ ok: true, json: async () => data }) }));
  };
  const context = { document, window, location: { protocol: 'http:', hash: '' }, localStorage, fetch, crypto: { randomUUID: () => 'busy-' + Math.random() }, URL, Blob, AbortController, CustomEvent, Event: CustomEvent, TextEncoder, setTimeout, clearTimeout, setInterval: () => 0, console };
  runInNewContext(readFileSync(new URL('../web/app.js', import.meta.url), 'utf8') + '\n' + readFileSync(new URL('../web/tracker.js', import.meta.url), 'utf8'), context);
  starts.forEach(fn => fn());
  return { nodes, store, calls, $: id => nodes.get(id) };
}
const tick = () => new Promise(resolve => setTimeout(resolve, 0));

test('failed read → manual entry → participate adds to Lịch bận and checks other busy slots only', async () => {
  const { $, calls, store } = mount();
  // Một lịch bận có sẵn trùng giờ.
  $('busy-title').value = 'Học Giải tích'; $('busy-start').value = '2026-11-20T07:30'; $('busy-end').value = '2026-11-20T09:00';
  await $('busy-form').fire('submit');
  $('announcement').value = 'Ngày hội Hiến máu nhân đạo, sáng thứ Sáu tuần sau ở nhà thi đấu.';
  const pending = $('extract-form').fire('submit');
  await tick();
  const importCall = calls.find(call => call.path === '/api/import');
  importCall.respond({ status: 'EXTRACTION_FAILED', activity: null, message: 'Không kết nối được Gemini trong thời gian chờ.' });
  await pending;
  assert.match($('error').textContent, /Không kết nối được Gemini/);
  assert.equal($('manual-entry').hidden, false);
  await $('manual-entry').fire('click');
  assert.equal($('review-section').hidden, false);
  assert.match($('extraction-engine').textContent, /tự nhập/);
  $('event-title').value = 'Ngày hội Hiến máu nhân đạo'; $('event-start').value = '2026-11-20T08:00'; $('event-end').value = '2026-11-20T11:00'; $('event-location').value = 'Nhà thi đấu';
  const clicked = $('participate-button').fire('click');
  await tick();
  const personal = JSON.parse(store.get('campusquest.personal.v1'));
  assert.equal(personal.busy.length, 2);
  const linked = personal.busy.find(item => item.participation_id);
  assert.equal(linked.title, '✧ Ngày hội Hiến máu nhân đạo');
  assert.equal(linked.start, '2026-11-20T08:00:00+07:00');
  const saved = JSON.parse(store.get('campusquest.participations.v1'));
  assert.equal(saved.length, 1);
  assert.equal(saved[0].drl.criterion_id, '4.2'); // gợi ý từ tên
  assert.match($('participate-status').textContent, /Đã thêm vào Lịch bận/);
  assert.equal($('busy-count').textContent, '2');
  const check = calls.find(call => call.path === '/api/review-check');
  assert.ok(check, 'tự so lịch sau khi tham gia');
  assert.equal(check.payload.confirmed, true);
  assert.deepEqual(check.payload.busy.map(item => item.title), ['Học Giải tích']);
  check.respond({ status: 'conflict', reason: 'Có khoảng trùng', conflicts: [{ reason: 'Trùng với lịch Học Giải tích', overlap_start: '2026-11-20T08:00', overlap_end: '2026-11-20T09:00' }], trace: [] });
  await clicked; await tick();
  assert.equal($('result-status').textContent, 'Có lịch trùng rồi');
  // ĐRL dự kiến được tính với tiêu chí gợi ý.
  await new Promise(resolve => setTimeout(resolve, 200));
  const plan = calls.find(call => call.path === '/api/drl/plan');
  assert.ok(plan);
  assert.equal(plan.payload.activities[0].criterion_id, '4.2');
  // Bỏ tham gia từ Lịch bận gỡ khoảng bận đã liên kết.
  const row = $('busy-list').children.find(child => child.className === 'linked-busy');
  const remove = row.children.find(child => child.textContent === 'Bỏ tham gia');
  await remove.fire('click');
  assert.equal(JSON.parse(store.get('campusquest.personal.v1')).busy.length, 1);
  assert.equal(JSON.parse(store.get('campusquest.participations.v1'))[0].status, 'cancelled');
});
