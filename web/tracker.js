'use strict';
/* CampusQuest — hoạt động tham gia, đồng bộ Lịch bận, xuất lịch .ics và ĐRL dự kiến.
 * Phần đầu là hàm thuần (kiểm thử bằng Node); phần DOM chạy khi có document.
 * Dữ liệu lưu trong localStorage của trình duyệt, không gửi tới dịch vụ AI.
 * Ước tính ĐRL gửi tới backend CampusQuest (/api/drl/plan), không tự cấp điểm.
 */
const PARTICIPATION_KEY = 'campusquest.participations.v1';
const DRL_KEY = 'campusquest.drl.v1';
const RECORD_STATUSES = ['planned', 'attended', 'missed', 'cancelled'];
const STATUS_LABELS = {upcoming: 'Sắp diễn ra', ongoing: 'Đang diễn ra', awaiting: 'Đã diễn ra · chờ bạn xác nhận',
  attended: 'Đã tham gia', missed: 'Không tham gia', open: 'Chưa có giờ cố định', cancelled: 'Đã bỏ'};
const RULE_SETS = {HCMUS_2020_QD1028: 'Quy chế 24–25 (QĐ 1028)', HCMUS_DRAFT_2026: 'Bộ điểm mới dự kiến'};
const DISCIPLINE_LABELS = {none: 'Không', khien_trach: 'Khiển trách', canh_cao: 'Cảnh cáo', dinh_chi: 'Đình chỉ', buoc_thoi_hoc: 'Buộc thôi học'};
const OPTION_LABELS = {
  btc: 'Ban tổ chức', ctv: 'Cộng tác viên', lop: 'Lớp', khoa: 'Khoa', truong: 'Trường', dhqg: 'ĐHQG',
  thanh_pho: 'Thành phố', quoc_gia: 'Quốc gia', quoc_te: 'Quốc tế',
  vo_dich: 'Vô địch', dac_biet: 'Giải Đặc biệt', nhat: 'Giải Nhất', nhi: 'Giải Nhì', ba: 'Giải Ba',
  khuyen_khich: 'Giải Khuyến khích', giai_phu: 'Giải phụ',
  hc_quoc_te: 'Huy chương Olympic/học thuật quốc tế', hc_quoc_gia: 'Huy chương quốc gia',
  bk_dhqg_ubnd: 'Bằng khen GĐ ĐHQG / Chủ tịch UBND', bk_doan_the: 'Bằng khen đoàn thể',
  gk_hieu_truong: 'Giấy khen Hiệu trưởng', gk_co_so: 'Giấy khen cấp xã / đoàn thể',
  khong_tham_gia: 'Không tham gia đủ nội dung', khong_dat: 'Bài thu hoạch không làm/không đạt'};
const ATTR_LABELS = {gpa: 'ĐTB học kỳ', gpa_delta: 'Mức tăng ĐTB', duration_hours: 'Số giờ tình nguyện', role: 'Vai trò',
  level: 'Cấp', result: 'Giải', form: 'Hình thức khen thưởng', status: 'Tình trạng', points: 'Điểm BTC công bố'};
const STAMP = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?\+07:00$/;

const shortText = (value, max) => typeof value === 'string' && value.trim() && [...value].length <= max ? value.trim() : null;
const optionalText = (value, max) => typeof value === 'string' && [...value].length <= max ? value.trim() : '';
function validStamp(value) { return typeof value === 'string' && STAMP.test(value) && Number.isFinite(Date.parse(value)); }
function safeUrl(value) {
  if (typeof value !== 'string' || !value || value.length > 2048 || /\s/.test(value)) return null;
  try { const url = new URL(value); return url.protocol === 'https:' && url.hostname && !url.username && !url.password ? value : null; } catch { return null; }
}
function cleanDrl(value) {
  const drl = value && typeof value === 'object' ? value : {};
  const attrs = {};
  if (drl.attrs && typeof drl.attrs === 'object' && !Array.isArray(drl.attrs)) {
    for (const [key, item] of Object.entries(drl.attrs).slice(0, 10)) {
      if (!/^[a-z_]{1,20}$/.test(key)) continue;
      if (typeof item === 'string' && item.length <= 40) attrs[key] = item;
      else if (typeof item === 'number' && Number.isFinite(item)) attrs[key] = item;
    }
  }
  const points = typeof drl.points === 'number' && Number.isFinite(drl.points) && Math.abs(drl.points) <= 100 ? drl.points : null;
  return {criterion_id: typeof drl.criterion_id === 'string' && /^[1-6]\.(?:\d{1,2}|[a-z])$/.test(drl.criterion_id) ? drl.criterion_id : null,
    attrs, points, achievement_key: shortText(drl.achievement_key, 100),
    activity_type: drl.activity_type === 'fundraising' ? 'fundraising' : 'normal', suggested: drl.suggested === true};
}

/** Kiểm tra dữ liệu một hoạt động tham gia. Trả {record} hoặc {error}. */
function participationRecord(input, now = new Date()) {
  if (!input || typeof input !== 'object') return {error: 'Thiếu thông tin hoạt động.'};
  const id = shortText(input.id, 300);
  const title = shortText(input.title, 300);
  if (!id) return {error: 'Thiếu mã hoạt động.'};
  if (!title) return {error: 'Cần tên hoạt động.'};
  const start = input.start ?? null, end = input.end ?? null;
  if ((start === null) !== (end === null)) return {error: 'Cần đủ giờ bắt đầu và kết thúc.'};
  if (start !== null && (!validStamp(start) || !validStamp(end))) return {error: 'Ngày giờ hoạt động chưa hợp lệ.'};
  if (start !== null && Date.parse(end) <= Date.parse(start)) return {error: 'Giờ kết thúc phải sau giờ bắt đầu.'};
  const status = RECORD_STATUSES.includes(input.status) ? input.status : 'planned';
  const stamp = now.toISOString();
  const points = Number.isInteger(input.source_points) && input.source_points >= 0 && input.source_points <= 100 ? input.source_points : null;
  return {record: {id, title, start, end, location: optionalText(input.location, 300), source_url: safeUrl(input.source_url),
    deadline: shortText(input.deadline, 240), source_points: points, status, drl: cleanDrl(input.drl),
    created_at: typeof input.created_at === 'string' && input.created_at.length <= 40 ? input.created_at : stamp,
    updated_at: stamp}};
}
function parseParticipations(raw) {
  try {
    if (typeof raw !== 'string' || raw.length > 2000000) return [];
    const data = JSON.parse(raw);
    if (!Array.isArray(data)) return [];
    const ids = new Set(), out = [];
    for (const item of data) {
      const parsed = participationRecord(item);
      if (!parsed.record || ids.has(parsed.record.id)) continue;
      ids.add(parsed.record.id);
      parsed.record.updated_at = typeof item.updated_at === 'string' && item.updated_at.length <= 40 ? item.updated_at : parsed.record.updated_at;
      out.push(parsed.record);
      if (out.length >= 300) break;
    }
    return out;
  } catch { return []; }
}
/** Thêm mới hoặc cập nhật theo id; giữ lựa chọn ĐRL đã có nếu bản mới chưa chọn. */
function upsertParticipation(records, record) {
  const old = records.find(item => item.id === record.id);
  if (!old) return [...records, record];
  const drl = record.drl.criterion_id ? record.drl : old.drl;
  return records.map(item => item.id === record.id ? {...record, drl, created_at: old.created_at,
    status: old.status === 'cancelled' || old.status === 'missed' ? 'planned' : old.status === 'attended' ? 'attended' : record.status} : item);
}
/** Trạng thái tự động theo thời gian hiện tại. */
function participationStatus(record, now = new Date()) {
  if (record.status !== 'planned') return record.status;
  if (!record.start || !record.end) return 'open';
  const time = now.getTime();
  if (time < Date.parse(record.start)) return 'upcoming';
  if (time < Date.parse(record.end)) return 'ongoing';
  return 'awaiting';
}
function busyFromParticipation(record) {
  const title = ('✧ ' + record.title);
  return {id: 'participation-' + record.id, title: [...title].slice(0, 300).join(''), start: record.start, end: record.end,
    location: record.location || '', participation_id: record.id};
}
/** Đồng bộ một chiều: hoạt động đang tham gia → Lịch bận. Không đụng tới lịch bận tự nhập. */
function syncBusy(busy, records) {
  const active = records.filter(item => item.start && item.end && (item.status === 'planned' || item.status === 'attended'));
  const wanted = new Map(active.map(item => [item.id, busyFromParticipation(item)]));
  const out = [], seen = new Set();
  let changed = false;
  for (const entry of busy) {
    if (!entry.participation_id) { out.push(entry); continue; }
    const next = wanted.get(entry.participation_id);
    if (!next || seen.has(entry.participation_id)) { changed = true; continue; }
    seen.add(entry.participation_id);
    if (['title', 'start', 'end', 'location'].some(key => entry[key] !== next[key]) || entry.id !== next.id) changed = true;
    out.push(next);
  }
  for (const [id, entry] of wanted) {
    if (seen.has(id) || out.length >= 300) continue;
    out.push(entry); changed = true;
  }
  return {busy: out, changed};
}
function icsText(value) {
  return String(value).replace(/\\/g, '\\\\').replace(/;/g, '\\;').replace(/,/g, '\\,').replace(/\r?\n/g, '\\n');
}
function icsUtc(value) { return new Date(Date.parse(value)).toISOString().replace(/[-:]/g, '').replace(/\.\d{3}/, ''); }
function foldLine(line) {
  const encoder = new TextEncoder();
  const parts = [];
  let current = '', size = 0;
  for (const char of line) {
    const bytes = encoder.encode(char).length;
    if (size + bytes > (parts.length ? 74 : 75)) { parts.push(current); current = ''; size = 0; }
    current += char; size += bytes;
  }
  parts.push(current);
  return parts.join('\r\n ');
}
/** Tệp iCalendar (RFC 5545) để nhập vào Google Calendar / Apple Calendar / Outlook. */
function buildICS(records, now = new Date()) {
  const lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//CampusQuest//Hoat dong tham gia//VI', 'CALSCALE:GREGORIAN',
    'METHOD:PUBLISH', 'X-WR-CALNAME:CampusQuest', 'X-WR-TIMEZONE:Asia/Ho_Chi_Minh'];
  for (const record of records) {
    if (!record.start || !record.end || !['planned', 'attended'].includes(record.status)) continue;
    const description = ['Hoạt động tham gia lưu từ CampusQuest.'];
    if (record.source_url) description.push('Bài gốc: ' + record.source_url);
    description.push('Luôn đối chiếu thông tin với bài gốc.');
    lines.push('BEGIN:VEVENT', 'UID:' + record.id.replace(/[^A-Za-z0-9._-]/g, '') + '@campusquest', 'DTSTAMP:' + icsUtc(now.toISOString()),
      'DTSTART:' + icsUtc(record.start), 'DTEND:' + icsUtc(record.end), 'SUMMARY:' + icsText(record.title));
    if (record.location) lines.push('LOCATION:' + icsText(record.location));
    lines.push('DESCRIPTION:' + icsText(description.join('\n')));
    if (record.source_url) lines.push('URL:' + record.source_url);
    lines.push('STATUS:CONFIRMED', 'BEGIN:VALARM', 'ACTION:DISPLAY', 'DESCRIPTION:' + icsText(record.title), 'TRIGGER:-PT1H', 'END:VALARM', 'END:VEVENT');
  }
  lines.push('END:VCALENDAR');
  return lines.map(foldLine).join('\r\n') + '\r\n';
}
const fold = value => String(value || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd').replace(/Đ/g, 'D').toLowerCase();
/** Gợi ý tiêu chí từ tên hoạt động; luôn cần sinh viên kiểm tra lại. */
function suggestCriterion(title, ruleSet = 'HCMUS_2020_QD1028') {
  const text = fold(title);
  const draft = ruleSet === 'HCMUS_DRAFT_2026';
  if (/hien mau/.test(text)) return draft ? '4.a' : '4.2';
  if (/quyen gop|gay quy/.test(text)) return draft ? null : '4.5';
  if (/tinh nguyen|mua he xanh|xuan tinh nguyen|cong ich|tiep suc mua thi/.test(text)) return draft ? '3.b' : '4.3';
  if (/tuyen truyen phap luat|phong chong (?:te nan|ma tuy|dich)/.test(text)) return draft ? null : '4.6';
  if (/tu van tuyen sinh|ngay hoi viec lam/.test(text)) return draft ? null : '3.8';
  if (/khao sat|dieu tra/.test(text)) return draft ? null : '2.3';
  if (/seminar|workshop|hoi thao|talkshow|chuyen de|tap huan|ky nang|huong nghiep|webinar/.test(text)) return draft ? null : '1.9';
  return null;
}
function emptyDrlProfile() {
  return {rule_set: 'HCMUS_2020_QD1028', scores: {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}, penalty: 0, discipline: 'none', on_leave: false,
    window_start: null, window_end: null};
}
function parseDrlProfile(raw) {
  const base = emptyDrlProfile();
  try {
    const data = typeof raw === 'string' && raw.length < 20000 ? JSON.parse(raw) : null;
    if (!data || typeof data !== 'object') return base;
    if (Object.hasOwn(RULE_SETS, data.rule_set)) base.rule_set = data.rule_set;
    for (const key of ['1', '2', '3', '4', '5']) {
      const value = data.scores?.[key];
      if (typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 100) base.scores[key] = value;
    }
    if (typeof data.penalty === 'number' && Number.isFinite(data.penalty) && data.penalty <= 0 && data.penalty >= -200) base.penalty = data.penalty;
    if (Object.hasOwn(DISCIPLINE_LABELS, data.discipline)) base.discipline = data.discipline;
    base.on_leave = data.on_leave === true;
    for (const key of ['window_start', 'window_end']) if (typeof data[key] === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(data[key])) base[key] = data[key];
    return base;
  } catch { return base; }
}
/** Hoạt động theo contract chung của thuật toán ĐRL. */
function drlActivity(record) {
  const drl = record.drl || cleanDrl({});
  const points = drl.points ?? record.source_points ?? null;
  return {id: record.id, name: record.title, criterion_id: drl.criterion_id, date: record.start ? record.start.slice(0, 10) : null,
    attrs: drl.attrs, points, achievement_key: drl.achievement_key, evidence: [], activity_type: drl.activity_type};
}
function drlPlanPayload(profile, records) {
  const active = records.filter(item => item.status === 'planned' || item.status === 'attended');
  return {planning: true, activities: active.map(drlActivity),
    profile: {...profile, scores: {...profile.scores}, counted_once: [], counted_activity_ids: [], best_points: {}}};
}
function totalOf(profile) {
  const sum = Object.values(profile.scores).reduce((a, b) => a + b, 0) + profile.penalty;
  return Math.max(0, Math.min(100, sum));
}
if (typeof module !== 'undefined' && module.exports) module.exports = {participationRecord, parseParticipations, upsertParticipation,
  participationStatus, busyFromParticipation, syncBusy, buildICS, foldLine, suggestCriterion, parseDrlProfile, drlActivity,
  drlPlanPayload, emptyDrlProfile, totalOf, STATUS_LABELS};

if (typeof document !== 'undefined') document.addEventListener('DOMContentLoaded', () => {
  const $ = id => document.getElementById(id);
  const make = (tag, text, className) => { const node = document.createElement(tag); if (text !== undefined && text !== null) node.textContent = text; if (className) node.className = className; return node; };
  let records = [], profile = emptyDrlProfile(), catalogs = {}, lastPlan = null, planTimer = null, planRevision = 0, busyBlocked = false;
  try { records = parseParticipations(localStorage.getItem(PARTICIPATION_KEY)); } catch {}
  try { profile = parseDrlProfile(localStorage.getItem(DRL_KEY)); } catch {}
  const notice = message => { $('tracker-status').textContent = message; };
  window.campusquestParticipationIds = () => records.filter(item => item.status !== 'cancelled').map(item => item.id);
  const persist = () => {
    try { localStorage.setItem(PARTICIPATION_KEY, JSON.stringify(records)); localStorage.setItem(DRL_KEY, JSON.stringify(profile)); }
    catch { notice('Trình duyệt không lưu được. Danh sách vẫn dùng được trong phiên này.'); }
  };
  const syncCalendar = () => window.dispatchEvent(new CustomEvent('campusquest:busy-sync', {detail: {records}}));
  const stamp = value => value ? value.slice(8, 10) + '/' + value.slice(5, 7) + '/' + value.slice(0, 4) + ' ' + value.slice(11, 16) : '';
  const range = record => record.start ? stamp(record.start) + ' → ' + (record.start.slice(0, 10) === record.end.slice(0, 10) ? record.end.slice(11, 16) : stamp(record.end)) : (record.deadline ? 'Hạn: ' + record.deadline : 'Chưa có giờ cố định');
  const setStatus = (id, status) => {
    records = records.map(item => item.id === id ? {...item, status, updated_at: new Date().toISOString()} : item);
    persist(); syncCalendar(); render(); schedulePlan();
  };
  const remove = id => { records = records.filter(item => item.id !== id); persist(); syncCalendar(); render(); schedulePlan(); };

  // ---- Danh sách hoạt động tham gia (mục Đang theo dõi)
  const renderList = () => {
    const now = new Date();
    const visible = records.filter(item => item.status !== 'cancelled');
    const order = {ongoing: 0, awaiting: 1, upcoming: 2, open: 3, attended: 4, missed: 5};
    visible.sort((a, b) => (order[participationStatus(a, now)] - order[participationStatus(b, now)]) || String(a.start || '9').localeCompare(String(b.start || '9')));
    $('participation-list').replaceChildren();
    for (const record of visible) {
      const status = participationStatus(record, now);
      const row = make('li', null, 'participation-item status-' + status);
      const head = make('div', null, 'participation-head');
      head.append(make('strong', record.title), make('span', STATUS_LABELS[status], 'status-chip chip-' + status));
      row.append(head, make('p', range(record), 'participation-time'));
      if (record.location) row.append(make('p', record.location, 'participation-location'));
      const actions = make('div', null, 'participation-actions');
      const button = (label, handler, cls = 'text-button') => { const node = make('button', label, cls); node.type = 'button'; node.addEventListener('click', handler); actions.append(node); };
      if (status === 'awaiting' || status === 'open' || status === 'ongoing') button('✓ Đã tham gia', () => setStatus(record.id, 'attended'));
      if (status === 'awaiting') button('Không tham gia', () => setStatus(record.id, 'missed'));
      if (status === 'upcoming' || status === 'open') button('Bỏ tham gia', () => { if (window.confirm('Bỏ “' + record.title + '” khỏi danh sách tham gia và Lịch bận?')) setStatus(record.id, 'cancelled'); });
      if (status === 'attended' || status === 'missed') button('Xóa khỏi danh sách', () => { if (window.confirm('Xóa “' + record.title + '” khỏi danh sách?')) remove(record.id); });
      if (record.source_url) { const link = make('a', 'Bài gốc ↗', 'text-button'); link.href = record.source_url; link.target = '_blank'; link.rel = 'noopener noreferrer'; actions.append(link); }
      row.append(actions);
      $('participation-list').append(row);
    }
    $('participation-empty').hidden = visible.length > 0;
    const active = visible.filter(item => ['upcoming', 'ongoing', 'awaiting', 'open'].includes(participationStatus(item, now))).length;
    $('participation-count').textContent = String(active);
    $('nav-drl-count').textContent = String(visible.filter(item => item.status !== 'missed').length);
    $('export-ics').disabled = !records.some(item => item.start && (item.status === 'planned' || item.status === 'attended'));
  };

  // ---- ĐRL dự kiến
  const loadCatalog = async ruleSet => {
    if (catalogs[ruleSet]) return catalogs[ruleSet];
    const response = await fetch('/api/drl/rules?rule_set=' + encodeURIComponent(ruleSet));
    if (!response.ok) throw new Error('Không tải được bảng tiêu chí.');
    catalogs[ruleSet] = await response.json();
    return catalogs[ruleSet];
  };
  const renderProfileForm = catalog => {
    $('drl-rule-set').value = profile.rule_set;
    for (const key of ['1', '2', '3', '4', '5']) {
      const input = $('drl-score-' + key);
      input.value = String(profile.scores[key]);
      if (catalog) { input.max = String(catalog.caps[key]); $('drl-cap-' + key).textContent = '/ ' + catalog.caps[key]; $('drl-name-' + key).textContent = key + '. ' + catalog.muc_names[key]; }
    }
    $('drl-penalty').value = String(profile.penalty);
    $('drl-discipline').value = profile.discipline;
    $('drl-on-leave').checked = profile.on_leave;
    $('drl-window-start').value = profile.window_start || '';
    $('drl-window-end').value = profile.window_end || '';
    $('drl-current').textContent = String(totalOf(profile));
  };
  const attrEditor = (record, criterion, onChange) => {
    const wrap = make('div', null, 'drl-attrs');
    const field = (label, control) => { const box = make('label', null, 'drl-attr'); box.append(make('span', label), control); wrap.append(box); };
    const select = (name, options) => {
      const node = make('select');
      node.append(Object.assign(make('option', 'Chọn…'), {value: ''}));
      options.forEach(value => node.append(Object.assign(make('option', OPTION_LABELS[value] || value), {value})));
      node.value = typeof record.drl.attrs[name] === 'string' ? record.drl.attrs[name] : '';
      node.addEventListener('change', () => onChange(drl => { drl.attrs = {...drl.attrs, [name]: node.value || undefined}; }));
      field(ATTR_LABELS[name] || name, node);
    };
    const number = (name, label, value, step = 'any') => {
      const node = make('input'); node.type = 'number'; node.step = step; node.inputMode = 'decimal'; node.value = value ?? '';
      node.addEventListener('change', () => onChange(drl => {
        const parsed = node.value === '' ? null : Number(node.value);
        if (name === 'points') drl.points = Number.isFinite(parsed) ? parsed : null;
        else drl.attrs = {...drl.attrs, [name]: Number.isFinite(parsed) ? parsed : undefined};
      }));
      field(label, node);
    };
    if (!criterion) return wrap;
    if (criterion.kind === 'ladder') number(criterion.attrs[0], ATTR_LABELS[criterion.attrs[0]] || criterion.attrs[0], record.drl.attrs[criterion.attrs[0]]);
    if (criterion.kind === 'table') select(criterion.attrs[0], criterion.options);
    if (criterion.kind === 'table2') { select('role', ['btc', 'ctv']); select('level', ['lop', 'khoa', 'truong', 'dhqg', 'thanh_pho', 'quoc_gia', 'quoc_te']); }
    if (criterion.kind === 'declared') number('points', ATTR_LABELS.points, record.drl.points ?? record.source_points, '1');
    if (criterion.best) {
      const node = make('input'); node.maxLength = 100; node.placeholder = 'Ví dụ: olympic-tin-2026'; node.value = record.drl.achievement_key || '';
      node.addEventListener('change', () => onChange(drl => { drl.achievement_key = node.value.trim() || null; }));
      field('Mã thành tích (cùng cuộc thi)', node);
    }
    return wrap;
  };
  const renderDrlItems = () => {
    const catalog = catalogs[profile.rule_set];
    const list = $('drl-items');
    list.replaceChildren();
    const active = records.filter(item => item.status === 'planned' || item.status === 'attended');
    $('drl-items-empty').hidden = active.length > 0;
    const results = new Map((lastPlan?.items || []).map(item => [item.activity_id, item]));
    for (const record of active) {
      const row = make('li', null, 'drl-item');
      const head = make('div', null, 'participation-head');
      head.append(make('strong', record.title), make('span', STATUS_LABELS[participationStatus(record)], 'status-chip chip-' + participationStatus(record)));
      row.append(head, make('p', range(record), 'participation-time'));
      const choose = make('select', null, 'drl-criterion');
      choose.setAttribute('aria-label', 'Tiêu chí ĐRL cho ' + record.title);
      choose.append(Object.assign(make('option', 'Chọn tiêu chí ĐRL…'), {value: ''}));
      const criteria = catalog ? catalog.criteria : [];
      for (const muc of [1, 2, 3, 4, 5, 6]) {
        const group = criteria.filter(item => item.muc === muc);
        if (!group.length) continue;
        const optgroup = document.createElement('optgroup');
        optgroup.label = 'Mục ' + muc + (catalog.muc_names[String(muc)] ? ' · ' + catalog.muc_names[String(muc)] : '');
        group.forEach(item => optgroup.append(Object.assign(make('option', item.id + ' ' + item.name + (item.kind === 'fixed' ? ' (' + (item.points > 0 ? '+' : '') + item.points + ')' : '')), {value: item.id})));
        choose.append(optgroup);
      }
      if (catalog?.declared_pattern && record.drl.criterion_id && !criteria.some(item => item.id === record.drl.criterion_id)) {
        choose.append(Object.assign(make('option', record.drl.criterion_id + ' (tiêu chí dự kiến)'), {value: record.drl.criterion_id}));
      }
      choose.value = record.drl.criterion_id || '';
      const update = mutate => {
        records = records.map(item => {
          if (item.id !== record.id) return item;
          const drl = {...item.drl, attrs: {...item.drl.attrs}};
          mutate(drl);
          drl.attrs = Object.fromEntries(Object.entries(drl.attrs).filter(([, value]) => value !== undefined && value !== ''));
          drl.suggested = false;
          return {...item, drl: cleanDrl(drl)};
        });
        persist(); schedulePlan(true);
      };
      choose.addEventListener('change', () => update(drl => { drl.criterion_id = choose.value || null; drl.attrs = {}; drl.points = null; drl.achievement_key = null; }));
      row.append(choose);
      if (record.drl.suggested && record.drl.criterion_id) row.append(make('small', 'Tiêu chí được gợi ý từ tên hoạt động. Hãy kiểm tra lại.', 'help'));
      row.append(attrEditor(record, criteria.find(item => item.id === record.drl.criterion_id) || (record.drl.criterion_id && catalog?.declared_pattern ? {kind: 'declared', attrs: ['points']} : null), update));
      const result = results.get(record.id);
      if (result) {
        const box = make('div', null, 'drl-result label-' + fold(result.label).replace(/\s+/g, '-'));
        const value = result.awarded > 0 ? '+' + result.awarded : String(result.awarded);
        box.append(make('span', result.label, 'drl-label'), make('strong', value + ' điểm'), make('p', result.reason));
        (result.notes || []).filter(note => !/thời gian đánh giá/.test(note)).forEach(note => box.append(make('small', note)));
        row.append(box);
      }
      list.append(row);
    }
  };
  const renderSummary = () => {
    const box = $('drl-summary');
    const current = totalOf(profile);
    $('drl-current').textContent = String(current);
    if (!lastPlan) { $('drl-projected').textContent = '—'; $('drl-grade').textContent = ''; $('drl-summary-note').textContent = 'Chọn tiêu chí cho các hoạt động để xem tổng dự kiến.'; return; }
    $('drl-projected').textContent = lastPlan.final_total === null ? 'Không đánh giá' : String(lastPlan.final_total);
    $('drl-grade').textContent = lastPlan.final_grade ? 'Xếp loại dự kiến: ' + lastPlan.final_grade : '';
    const notes = [];
    if (lastPlan.gained !== null) notes.push(lastPlan.gained > 0 ? 'Các hoạt động đã chọn có thể cộng thêm ' + lastPlan.gained + ' điểm.' : lastPlan.gained < 0 ? 'Tổng dự kiến giảm ' + (-lastPlan.gained) + ' điểm.' : 'Các hoạt động hiện chưa cộng thêm điểm.');
    if (lastPlan.grade_note) notes.push(lastPlan.grade_note);
    const suggestion = [...lastPlan.items].reverse().find(item => item.suggestion)?.suggestion;
    if (suggestion && lastPlan.final_total !== null && lastPlan.final_total < 100) notes.push('Gợi ý: mục ' + suggestion.muc + ' còn ' + suggestion.room + ' điểm trống.');
    if (!profile.window_start || !profile.window_end) notes.push('Nhập thời gian đánh giá của học kỳ để kiểm tra ngày hoạt động.');
    $('drl-summary-note').textContent = notes.join(' ');
    box.dataset.state = lastPlan.final_total === null ? 'none' : 'ready';
  };
  const runPlan = async () => {
    const revision = ++planRevision;
    const payload = drlPlanPayload(profile, records);
    if (!payload.activities.length) { lastPlan = null; renderDrlItems(); renderSummary(); return; }
    try {
      const response = await fetch('/api/drl/plan', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
      const data = await response.json().catch(() => null);
      if (revision !== planRevision) return;
      if (!response.ok || !data || !Array.isArray(data.items)) throw new Error(data?.error || 'Chưa tính được ĐRL dự kiến.');
      lastPlan = data; $('drl-error').hidden = true;
    } catch (error) {
      if (revision !== planRevision) return;
      lastPlan = null; $('drl-error').textContent = error.message || 'Chưa tính được ĐRL dự kiến.'; $('drl-error').hidden = false;
    }
    renderDrlItems(); renderSummary();
  };
  const schedulePlan = (soon = false) => { clearTimeout(planTimer); planTimer = setTimeout(runPlan, soon ? 150 : 400); };
  const renderDrl = async () => {
    try { await loadCatalog(profile.rule_set); $('drl-error').hidden = true; }
    catch (error) { $('drl-error').textContent = error.message; $('drl-error').hidden = false; }
    renderProfileForm(catalogs[profile.rule_set]); renderDrlItems(); renderSummary();
  };
  const render = () => { renderList(); renderDrlItems(); renderSummary(); };

  // ---- Sự kiện từ màn Duyệt thông tin
  window.addEventListener('campusquest:participate', event => {
    const detail = event.detail || {};
    const old = records.find(item => item.id === detail.id);
    const suggested = !old?.drl?.criterion_id ? suggestCriterion(detail.title, profile.rule_set) : null;
    const parsed = participationRecord({...detail, status: 'planned', created_at: old?.created_at,
      drl: suggested ? {criterion_id: suggested, suggested: true} : (old?.drl || {})});
    if (parsed.error) { event.detail.result = {error: parsed.error}; return; }
    records = upsertParticipation(records, parsed.record);
    persist(); syncCalendar(); render(); schedulePlan(true);
    event.detail.result = {record: parsed.record, updated: Boolean(old)};
  });
  window.addEventListener('campusquest:participation-cancel', event => {
    const id = event.detail?.id;
    if (records.some(item => item.id === id)) setStatus(id, 'cancelled');
  });
  window.addEventListener('campusquest:reset', () => {
    records = []; profile = emptyDrlProfile(); lastPlan = null;
    try { localStorage.removeItem(PARTICIPATION_KEY); localStorage.removeItem(DRL_KEY); } catch {}
    renderProfileForm(catalogs[profile.rule_set]); render();
  });
  window.addEventListener('nhip:state', event => { busyBlocked = Boolean(event.detail?.pending); });

  // ---- Form hồ sơ ĐRL
  const readProfile = () => {
    const number = (id, low, high) => { const value = Number($(id).value); return Number.isFinite(value) ? Math.max(low, Math.min(high, value)) : 0; };
    const caps = catalogs[$('drl-rule-set').value]?.caps || {};
    profile = {...profile, rule_set: $('drl-rule-set').value, penalty: -Math.abs(number('drl-penalty', -200, 200)),
      discipline: $('drl-discipline').value, on_leave: $('drl-on-leave').checked,
      window_start: $('drl-window-start').value || null, window_end: $('drl-window-end').value || null,
      scores: Object.fromEntries(['1', '2', '3', '4', '5'].map(key => [key, number('drl-score-' + key, 0, caps[key] || 100)]))};
    persist();
  };
  ['drl-score-1', 'drl-score-2', 'drl-score-3', 'drl-score-4', 'drl-score-5', 'drl-penalty', 'drl-discipline', 'drl-on-leave', 'drl-window-start', 'drl-window-end']
    .forEach(id => $(id).addEventListener('change', () => { readProfile(); renderSummary(); schedulePlan(); }));
  $('drl-rule-set').addEventListener('change', async () => {
    readProfile();
    records = records.map(item => ({...item, drl: item.drl.suggested || !item.drl.criterion_id
      ? cleanDrl({criterion_id: suggestCriterion(item.title, profile.rule_set), suggested: true}) : item.drl}));
    persist(); lastPlan = null; await renderDrl(); schedulePlan(true);
  });
  $('drl-add-form').addEventListener('submit', event => {
    event.preventDefault();
    const title = $('drl-add-title').value.trim();
    const parsed = participationRecord({id: 'MANUAL-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8), title, status: 'attended',
      drl: {criterion_id: suggestCriterion(title, profile.rule_set), suggested: true}});
    if (parsed.error) { $('drl-error').textContent = parsed.error; $('drl-error').hidden = false; return; }
    records = upsertParticipation(records, parsed.record); $('drl-add-form').reset(); persist(); render(); schedulePlan(true);
  });
  $('export-ics').addEventListener('click', () => {
    const text = buildICS(records);
    const url = URL.createObjectURL(new Blob([text], {type: 'text/calendar;charset=utf-8'}));
    const link = make('a'); link.href = url; link.download = 'campusquest-hoat-dong.ics'; document.body.append(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    notice('Đã tạo tệp lịch. Mở tệp để thêm vào Google Calendar, Apple Calendar hoặc Outlook.');
  });

  // Theo dõi tự động: cập nhật trạng thái mỗi phút và khi quay lại tab.
  setInterval(() => { if (!busyBlocked) renderList(); }, 60000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) renderList(); });
  syncCalendar(); render(); renderDrl(); schedulePlan();
});
