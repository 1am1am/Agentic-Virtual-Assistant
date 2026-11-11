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
function parseSaved(raw) {
  const empty = { busy: [], preferences: [] };
  try {
    if (typeof raw !== 'string' || raw.length > 2000000) return empty;
    const data = JSON.parse(raw);
    if (!data || typeof data !== 'object') return empty;
    const interval = x => x && typeof x.title === 'string' && typeof x.start === 'string' && typeof x.end === 'string' && x.start.endsWith('+07:00') && x.end.endsWith('+07:00') && !validateEvent({ ...x, start: toLocal(x.start), end: toLocal(x.end) }).length;
    const ids = new Set();
    return {
      busy: Array.isArray(data.busy) ? data.busy.filter(x => interval(x) && typeof x.id === 'string' && x.id.length > 0 && x.id.length <= 300 && typeof x.location === 'string' && !ids.has(x.id) && ids.add(x.id)).slice(0, 300).map(x => ({ id: x.id, title: x.title, start: x.start, end: x.end, location: x.location })) : [],
      preferences: Array.isArray(data.preferences) ? data.preferences.filter(x => interval(x) && ['Giữ hoạt động', 'Giữ lịch bận', 'Xử lý sau'].includes(x.choice)).slice(-300).map(x => ({ title: x.title, start: x.start, end: x.end, choice: x.choice })) : []
    };
  } catch { return empty; }
}
if (typeof module !== 'undefined' && module.exports) module.exports = { toISO, toLocal, validateEvent, validSource, parseSaved };

if (typeof document !== 'undefined') document.addEventListener('DOMContentLoaded', () => {
  const $ = id => document.getElementById(id);
  const storageKey = 'nhip-hoc.personal.v1';
  const state = { busy: [], preferences: [], extraction: null, result: null, revision: 0, pending: false };
  const text = (id, value) => { $(id).textContent = value; };
  const show = (id, visible) => { $(id).hidden = !visible; };
  const strings = value => Array.isArray(value) ? value.map(x => typeof x === 'string' ? x : JSON.stringify(x)) : [];
  const list = (id, values) => { const target = $(id); target.replaceChildren(); strings(values).forEach(value => { const item = document.createElement('li'); item.textContent = value; target.append(item); }); };
  const element = (tag, value, className) => { const node = document.createElement(tag); node.textContent = value; if (className) node.className = className; return node; };
  const notice = message => { text('storage-notice', message); show('storage-notice', true); };
  const error = message => { text('error', message); show('error', !!message); };
  const stamp = value => { const local = toLocal(value); if (!local) return 'Chưa rõ'; const [date, time] = local.split('T'); return date.split('-').reverse().join('/') + ' ' + time; };
  const eventValues = prefix => ({ title: $(prefix + '-title').value.trim(), start: $(prefix + '-start').value, end: $(prefix + '-end').value, location: $(prefix + '-location').value.trim() });
  const clearResult = (message = 'Dữ liệu đã thay đổi. Hãy kiểm tra lại để có kết quả mới.') => {
    state.revision += 1; state.result = null; show('result-content', false); show('result-empty', true); text('result-empty', message);
  };
  const save = () => { try { localStorage.setItem(storageKey, JSON.stringify({ busy: state.busy, preferences: state.preferences })); } catch { notice('Trình duyệt không cho phép lưu dữ liệu. Bạn vẫn có thể dùng phiên này; dữ liệu có thể mất khi đóng trang.'); } };
  try {
    const raw = localStorage.getItem(storageKey);
    Object.assign(state, parseSaved(raw));
    if (raw) { try { const parsed = JSON.parse(raw); if (!parsed || !Array.isArray(parsed.busy) || !Array.isArray(parsed.preferences) || parsed.busy.length !== state.busy.length || parsed.preferences.length !== state.preferences.length) notice('Một phần dữ liệu đã lưu không hợp lệ và đã được bỏ qua. Hãy rà soát lại lịch bận.'); } catch { notice('Dữ liệu đã lưu không đọc được. Phiên này bắt đầu với lịch bận trống; bạn cần rà soát lại.'); } }
  } catch { notice('Không thể đọc bộ nhớ trình duyệt. Ứng dụng vẫn hoạt động trong phiên này.'); }
  const renderBusy = () => {
    const target = $('busy-list'); target.replaceChildren();
    state.busy.forEach(item => {
      const row = document.createElement('li'); row.append(element('strong', item.title), element('p', stamp(item.start) + ' → ' + stamp(item.end) + ' · UTC+07'), element('p', item.location || 'Địa điểm chưa rõ'));
      const remove = element('button', 'Xóa khoảng bận'); remove.type = 'button'; remove.disabled = state.pending; remove.setAttribute('aria-label', 'Xóa lịch bận ' + item.title);
      remove.addEventListener('click', () => { if (!window.confirm('Xóa khoảng bận “' + item.title + '”? Bạn sẽ cần kiểm tra lịch lại.')) return; state.busy = state.busy.filter(x => x.id !== item.id); $('schedule-confirmed').checked = false; clearResult(); renderBusy(); save(); }); row.append(remove); target.append(row);
    }); text('busy-count', String(state.busy.length)); show('busy-empty', state.busy.length === 0);
  };
  const updateIssues = () => { const values = eventValues('event'); const issues = validateEvent(values); if (!values.location) issues.push('Địa điểm chưa rõ. Vẫn có thể so thời gian nhưng không thể đánh giá di chuyển.'); list('review-issues', issues); };
  const setPending = (pending, message = 'Đang xử lý…') => {
    state.pending = pending; text('processing', message); show('processing', pending);
    document.querySelectorAll('button').forEach(button => { button.disabled = pending; });
    document.querySelectorAll('form input, form textarea, #schedule-confirmed').forEach(input => { input.disabled = pending; });
    $('analyze-button').textContent = pending && message.includes('phân tích') ? 'Đang phân tích…' : 'Phân tích thông báo →';
    if (location.protocol === 'file:') { $('analyze-button').disabled = true; $('check-button').disabled = true; $('knowledge-button').disabled = true; }
    $('main').setAttribute('aria-busy', String(pending));
  };
  const request = async (path, payload) => {
    if (location.protocol === 'file:') throw new Error('Chạy python3 server.py và mở http://127.0.0.1:8765 để phân tích');
    const controller = new AbortController(); const timeout = setTimeout(() => controller.abort(), 90000);
    try {
      const response = await fetch(path, { method: payload === undefined ? 'GET' : 'POST', headers: payload === undefined ? {} : { 'Content-Type': 'application/json' }, ...(payload === undefined ? {} : { body: JSON.stringify(payload) }), signal: controller.signal });
      let data; try { data = await response.json(); } catch { throw new Error('Máy chủ trả về dữ liệu không đọc được. Vui lòng thử lại.'); }
      if (!response.ok) throw new Error(typeof data.error === 'string' ? data.error : 'Máy chủ chưa thể xử lý yêu cầu (' + response.status + ').');
      return data;
    } catch (err) {
      if (err.name === 'AbortError') throw new Error('Yêu cầu quá thời gian chờ. Kiểm tra máy chủ cục bộ rồi thử lại.');
      if (err instanceof TypeError) throw new Error('Không kết nối được máy chủ. Kiểm tra kết nối và chạy python3 server.py; không có kết quả mới được tạo.');
      throw err;
    } finally { clearTimeout(timeout); }
  };
  const clearExtraction = () => {
    state.extraction = null; $('time-confirmed').checked = false; $('schedule-confirmed').checked = false; show('review-content', false); show('review-empty', true); text('review-state', 'Cần phân tích'); clearResult();
  };
  $('announcement').addEventListener('input', clearExtraction); $('source-url').addEventListener('input', clearExtraction);
  $('demo-button').addEventListener('click', () => {
    $('announcement').value = 'VÍ DỤ GIẢ ĐỊNH — KHÔNG PHẢI THÔNG BÁO THẬT\nTên hoạt động: Workshop AI\nThời gian: 07:30–11:00 ngày 08/11/2026.\nĐịa điểm: Trường ĐH Khoa học tự nhiên, cơ sở Nguyễn Văn Cừ.\nMẫu chỉ dùng để thử phân tích, không thêm lịch bận và không xác nhận đăng ký.';
    $('source-url').value = ''; clearExtraction(); error(''); $('announcement').focus();
  });
  $('extract-form').addEventListener('submit', async e => {
    e.preventDefault(); if (state.pending) return;
    const announcement = $('announcement').value.trim(), source = $('source-url').value.trim();
    if (!announcement) { error('Hãy dán nội dung thông báo trước khi phân tích.'); return; }
    if ([...announcement].length > 20000) { clearExtraction(); error('Nội dung thông báo tối đa 20.000 ký tự.'); return; }
    if (!validSource(source)) { error('Liên kết nguồn cần có định dạng http:// hoặc https:// hợp lệ.'); return; }
    clearExtraction(); error(''); const revision = state.revision; setPending(true, 'Đang phân tích thông báo…');
    try {
      const data = await request('/api/extract', { text: announcement, source_url: source });
      if (revision !== state.revision) return;
      if (!data || typeof data !== 'object' || !['rules', 'ollama'].includes(data.engine)) throw new Error('Phản hồi trích xuất không hợp lệ. Chưa có thông tin nào được xác nhận.');
      state.extraction = data; text('source-text', announcement); text('source-reference', source ? 'Liên kết do bạn nhập (chưa được đọc): ' + source : 'Không có liên kết nguồn. Đang đối chiếu với văn bản bạn đã dán.');
      text('extraction-engine', data.engine === 'ollama' ? 'AI cục bộ · cần đối chiếu nguồn' : 'Bộ quy tắc cục bộ · không dùng AI sinh nội dung (chế độ dự phòng)');
      const evidence = $('evidence'); evidence.replaceChildren();
      for (const [key, label] of [['title', 'Tên hoạt động'], ['start', 'Bắt đầu'], ['end', 'Kết thúc'], ['location', 'Địa điểm']]) { evidence.append(element('dt', label), element('dd', typeof data.evidence?.[key] === 'string' && data.evidence[key] ? data.evidence[key] : 'Chưa có căn cứ rõ trong nguồn.')); }
      $('event-title').value = typeof data.title === 'string' ? data.title : ''; $('event-start').value = toLocal(data.start); $('event-end').value = toLocal(data.end); $('event-location').value = typeof data.location === 'string' ? data.location : '';
      list('extract-warnings', data.warnings); $('time-confirmed').checked = false; updateIssues(); text('review-state', 'Chờ bạn đối chiếu'); show('review-content', true); show('review-empty', false);
    } catch (err) { error(err.message); } finally { setPending(false); }
  });
  ['event-title', 'event-start', 'event-end', 'event-location'].forEach(id => $(id).addEventListener('input', () => { $('time-confirmed').checked = false; if (id === 'event-start' || id === 'event-end') $('schedule-confirmed').checked = false; clearResult(); updateIssues(); text('review-state', 'Đã sửa · cần xác nhận'); }));
  $('time-confirmed').addEventListener('change', () => { clearResult(); text('review-state', $('time-confirmed').checked ? 'Đã đối chiếu' : 'Chờ bạn đối chiếu'); });
  $('schedule-confirmed').addEventListener('change', () => clearResult());
  ['busy-title', 'busy-start', 'busy-end', 'busy-location'].forEach(id => $(id).addEventListener('input', () => { $('schedule-confirmed').checked = false; clearResult('Bạn đang sửa lịch bận. Hãy thêm khoảng bận, xác nhận phạm vi và kiểm tra lại.'); }));
  $('busy-form').addEventListener('submit', e => {
    e.preventDefault(); if (state.pending) return; const values = eventValues('busy'), issues = validateEvent(values); if (state.busy.length >= 300) issues.push('Tối đa 300 khoảng bận. Hãy xóa khoảng không còn dùng trước khi thêm.'); list('busy-errors', issues); if (issues.length) return;
    state.busy.push({ id: typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : 'busy-' + Date.now() + '-' + Math.random().toString(36).slice(2), title: values.title, start: toISO(values.start), end: toISO(values.end), location: values.location });
    $('busy-form').reset(); $('schedule-confirmed').checked = false; clearResult(); renderBusy(); save();
  });
  $('review-form').addEventListener('submit', async e => {
    e.preventDefault(); if (state.pending || !state.extraction) return; error(''); clearResult();
    if (Object.values(eventValues('busy')).some(Boolean)) { $('schedule-confirmed').checked = false; error('Bạn đang sửa lịch bận chưa được thêm. Hãy thêm khoảng bận hoặc xóa các ô nháp trước khi kiểm tra.'); return; }
    const values = eventValues('event'), confirmed = $('time-confirmed').checked, revision = state.revision;
    if ([values.title, values.location].some(value => [...value].length > 300)) { error('Tên hoạt động và địa điểm tối đa 300 ký tự.'); return; }
    setPending(true, 'Đang đối chiếu lịch bận…');
    try {
      const data = await request('/api/check', { event: { title: values.title, start: toISO(values.start), end: toISO(values.end), location: values.location, confirmed, time_confirmed: confirmed }, busy: state.busy, schedule_confirmed: $('schedule-confirmed').checked });
      if (revision !== state.revision) return;
      if (!data || !['conflict', 'clear', 'insufficient'].includes(data.status)) throw new Error('Phản hồi kiểm tra không hợp lệ; chưa thể kết luận về lịch.');
      state.result = data; text('result-status', { conflict: 'Trùng lịch', clear: 'Không trùng lịch', insufficient: 'Chưa đủ dữ liệu' }[data.status]); $('result-status').className = 'status-' + data.status;
      text('result-reason', typeof data.reason === 'string' ? data.reason : 'Hãy đối chiếu lại dữ liệu.'); list('check-warnings', data.warnings);
      const conflicts = $('conflicts'); conflicts.replaceChildren();
      if (Array.isArray(data.conflicts)) data.conflicts.forEach(item => { const row = document.createElement('li'); row.append(element('strong', item.title || 'Lịch bận'), element('p', 'Lịch bận: ' + stamp(item.start) + ' → ' + stamp(item.end) + ' · UTC+07'), element('p', 'Khoảng trùng: ' + stamp(item.overlap_start) + ' → ' + stamp(item.overlap_end) + ' · UTC+07')); conflicts.append(row); });
      list('trace', [...strings(state.extraction.trace), ...strings(data.trace)]); show('conflict-actions', data.status === 'conflict'); text('preference', 'Lựa chọn chỉ được ghi nhận; không xóa lịch bận hay làm mất khoảng trùng.'); show('result-empty', false); show('result-content', true);
    } catch (err) { error(err.message); } finally { setPending(false); }
  });
  document.querySelectorAll('[data-choice]').forEach(button => button.addEventListener('click', () => {
    if (state.result?.status !== 'conflict') return;
    const values = eventValues('event'); state.preferences.push({ title: values.title, start: toISO(values.start), end: toISO(values.end), choice: button.dataset.choice }); state.preferences = state.preferences.slice(-300); save();
    text('preference', 'Đã ghi nhận: ' + button.dataset.choice + '. Kết quả vẫn là Trùng lịch; lịch bận không bị xóa và khoảng trùng chưa được giải quyết.');
  }));
  $('reset-data').addEventListener('click', () => {
    if (!window.confirm('Xóa tất cả lịch bận và lựa chọn đã lưu trên trình duyệt này? Thao tác không thể hoàn tác.')) return;
    state.busy = []; state.preferences = []; $('schedule-confirmed').checked = false; clearExtraction(); $('extract-form').reset(); $('review-form').reset(); $('busy-form').reset(); renderBusy();
    try { localStorage.removeItem(storageKey); notice('Đã xóa lịch bận và lựa chọn đã lưu trên trình duyệt này.'); } catch { notice('Đã xóa dữ liệu phiên này, nhưng trình duyệt không cho phép xóa bộ nhớ. Hãy xóa dữ liệu trang trong cài đặt trình duyệt nếu cần.'); }
  });
  let knowledgeRevision = 0;
  $('knowledge-query').addEventListener('input', () => { knowledgeRevision += 1; $('knowledge-results').replaceChildren(element('p', 'Từ khóa đã thay đổi. Hãy tra cứu lại để xem căn cứ mới.', 'empty-note')); });
  $('knowledge-form').addEventListener('submit', async e => {
    e.preventDefault(); if (state.pending) return; const query = $('knowledge-query').value.trim(); if (!query) return; error(''); $('knowledge-results').replaceChildren(); const revision = ++knowledgeRevision; setPending(true, 'Đang tìm tài liệu cục bộ…');
    try {
      const data = await request('/api/knowledge?q=' + encodeURIComponent(query));
      if (revision !== knowledgeRevision) return;
      const results = Array.isArray(data) ? data : data.results;
      if (!Array.isArray(results) || results.some(item => !item || typeof item !== 'object')) throw new Error('Phản hồi tra cứu không hợp lệ. Chưa có căn cứ để hiển thị.');
      if (typeof data.notice === 'string' && data.notice) $('knowledge-results').append(element('p', data.notice, 'help'));
      if (!results.length) $('knowledge-results').append(element('p', 'Không tìm thấy đoạn phù hợp trong tài liệu cục bộ. Hãy thử từ khóa khác.', 'empty-note'));
      results.forEach(item => { const article = document.createElement('article'); article.append(element('h3', item.title || 'Tài liệu'), element('p', 'Nguồn: ' + (item.source || 'Chưa rõ') + (item.page !== undefined && item.page !== null ? ' · Trang ' + item.page : '') + (Number.isFinite(item.score) ? ' · Điểm truy hồi: ' + item.score : ''), 'provenance'), element('p', item.excerpt || 'Không có trích đoạn.')); $('knowledge-results').append(article); });
    } catch (err) { error(err.message); $('knowledge-results').append(element('p', 'Chưa thể tải kết quả tra cứu.', 'empty-note')); } finally { setPending(false); }
  });
  renderBusy(); setPending(false);
  if (location.protocol === 'file:') { show('file-notice', true); text('connection-status', 'Đang mở tệp · chưa có máy chủ'); }
  else request('/api/health').then(data => { text('connection-status', 'Đã kết nối máy chủ cục bộ'); text('engine-status', data.ai?.available ? 'AI cục bộ sẵn sàng' + (data.ai.model ? ' · ' + data.ai.model : '') + '. Nội dung AI cần được đối chiếu.' : 'AI chưa sẵn sàng. Dùng bộ quy tắc cục bộ; không dùng AI sinh nội dung.'); }).catch(() => { text('connection-status', 'Chưa kết nối được máy chủ'); text('engine-status', 'Chạy python3 server.py và kiểm tra lại kết nối. Không có kết quả giả lập.'); });
  window.addEventListener('offline', () => text('connection-status', 'Thiết bị báo ngoại tuyến · kiểm tra máy chủ cục bộ'));
});
