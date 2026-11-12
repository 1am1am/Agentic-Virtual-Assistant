"""Đọc các dòng lịch có nhãn rõ ràng thành Proposal, không cần AI.

Dùng cho hai trường hợp đọc thông báo hay thất bại:

1. Khối "Dữ liệu lịch sự kiện do nguồn công bố" mà bảng tin tạo từ API lịch sự kiện
   HCMUS. Đây là dữ liệu máy do nguồn công bố (Bắt đầu/Kết thúc dạng ISO), nên đọc
   tất định thay vì nhờ AI đoán lại.
2. AI tạm thời lỗi (hết lượt, quá thời gian, sai cấu trúc). Nếu bài có dòng
   "Bắt đầu: … / Kết thúc: …" hoặc "Thời gian: 08:30–11:00 ngày 20/11/2026" thì vẫn
   tạo được bản nháp để sinh viên duyệt.

Đầu ra chỉ là một Proposal có trích dẫn nguyên văn. Proposal vẫn đi qua đúng bộ kiểm
chứng ``agent_v2.activity_from_proposal`` như đầu ra AI, nên không có giá trị nào
được thêm nếu không khớp từng ký tự với bài gốc. Khi không có đủ giờ bắt đầu và giờ
kết thúc, hàm trả ``None`` để không tạo bản nháp nửa vời.
"""
import re
import unicodedata

SOURCE_DATA_MARKER = 'Dữ liệu lịch sự kiện do nguồn công bố'
PREFIX = r'^[\t ]*(?:[-–•*]\s*|\d+[.)]\s*)?'
START = re.compile(PREFIX + r'(?:thời gian\s+)?(?:bắt đầu|start(?:\s+time)?)\s*[:：]\s*(?P<value>.+?)\s*$', re.I | re.M)
END = re.compile(PREFIX + r'(?:thời gian\s+)?(?:kết thúc|end(?:\s+time)?)\s*[:：]\s*(?P<value>.+?)\s*$', re.I | re.M)
RANGE = re.compile(PREFIX + r'thời gian(?:\s+(?:tổ chức|diễn ra))?\s*[:：]\s*(?P<value>.+?)\s*$', re.I | re.M)
VENUE = re.compile(PREFIX + r'(?:địa điểm(?:\s+tổ chức)?|nơi tổ chức|venue)\s*[:：]\s*(?P<value>.+?)\s*$', re.I | re.M)
ZONE = re.compile(PREFIX + r'múi giờ\s*[:：]\s*(?P<value>.+?)\s*$', re.I | re.M)
POINTS = re.compile(r'(?<!\d)(\d{1,2})\s*điểm\s*(?:rèn luyện|ĐRL)\b', re.I)
VIETNAM_ZONES = {'utc+7', 'utc+07', 'utc+07:00', 'gmt+7', 'gmt+07:00', '+07:00', '+0700',
                 'asia/ho_chi_minh', 'asia/saigon', 'ict', 'giờ việt nam'}
DATE = r'(?:(?P<d>\d{1,2})/(?P<m>\d{1,2})/(?P<y>\d{4})|(?P<iy>\d{4})-(?P<im>\d{2})-(?P<id>\d{2}))'
CLOCK = r'(?P<h>\d{1,2})\s*(?::|[hHgG]|giờ)\s*(?P<min>\d{2})?(?::\d{2})?'
DATE_RE = re.compile(r'(?<!\d)' + DATE + r'(?!\d)')
CLOCK_RE = re.compile(r'(?<![\d/-])' + CLOCK + r'(?!\d)')
PENDING = re.compile(r'sẽ thông báo|thông báo sau|chưa xác định|chưa rõ|\btba\b|\btbd\b', re.I)
REGISTRATION = re.compile(r'đăng ký|registration|deadline|check[ -]?in|hạn chót|hạn nộp', re.I)


def _nfc(text):
    return unicodedata.normalize('NFC', text)


def _quote(raw, match):
    """Trích nguyên văn cả dòng để bộ kiểm chứng tìm thấy trong bài gốc."""
    return match.group(0).strip()


def _occurrence(raw, quote, position):
    count, offset = 0, -1
    while True:
        offset = raw.find(quote, offset + 1)
        if offset < 0 or offset > position:
            return max(count, 1)
        count += 1


def _date(match):
    if match['y']:
        return int(match['y']), int(match['m']), int(match['d'])
    return int(match['iy']), int(match['im']), int(match['id'])


def _clocks(value):
    # Bỏ phần ngày trước để "2026-11-12" hay "20/11" không bị hiểu là giờ.
    stripped = DATE_RE.sub(lambda m: ' ' * len(m.group(0)), value)
    out = []
    for match in CLOCK_RE.finditer(stripped):
        hour, minute = int(match['h']), int(match['min'] or 0)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            out.append((hour, minute))
    return out


def _components(year, month, day, hour, minute):
    refs = {key: 0 for key in ('year', 'month', 'day', 'hour', 'minute')}
    refs['period'] = None
    return {'year': year, 'month': month, 'day': day, 'hour': hour, 'minute': minute, 'period': None,
            'evidence_refs': refs}


def _time_candidate(field, role, quote, occurrence, year, month, day, hour, minute):
    value = '%04d-%02d-%02dT%02d:%02d' % (year, month, day, hour, minute)
    return {'field': field, 'value': value, 'session_id': 'S1', 'role': role,
            'evidence': [{'quote': quote, 'occurrence': occurrence}],
            'components': _components(year, month, day, hour, minute)}


def _single_point(raw, regex):
    """Một dòng có nhãn với đúng một ngày và một giờ."""
    for match in regex.finditer(raw):
        value = match['value']
        if REGISTRATION.search(value):
            continue
        dates = list(DATE_RE.finditer(value))
        clocks = _clocks(value)
        if len(dates) != 1 or len(clocks) != 1:
            continue
        quote = _quote(raw, match)
        return quote, _occurrence(raw, quote, match.start()), _date(dates[0]), clocks[0]
    return None


def _range(raw):
    """"Thời gian: 08:30–11:00 ngày 20/11/2026" — một ngày, hai mốc giờ."""
    for match in RANGE.finditer(raw):
        value = match['value']
        if REGISTRATION.search(value) or PENDING.search(value):
            continue
        dates = list(DATE_RE.finditer(value))
        clocks = _clocks(value)
        if len(dates) != 1 or len(clocks) != 2 or not re.search(r'[–—-]|\bđến\b|\btới\b', value):
            continue
        quote = _quote(raw, match)
        return quote, _occurrence(raw, quote, match.start()), _date(dates[0]), clocks
    return None


def _title(raw):
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        if (len(text) > 300 or text.startswith(SOURCE_DATA_MARKER) or START.match(text) or END.match(text)
                or RANGE.match(text) or VENUE.match(text) or ZONE.match(text) or re.match(r'https?://', text)):
            return None
        return text
    return None


def structured_proposal(raw):
    """Trả Proposal theo schema của agent_v2, hoặc None khi không đủ dữ liệu."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    if not unicodedata.is_normalized('NFC', raw):
        raw_view = raw  # Bộ kiểm chứng tự ánh xạ NFC; ở đây chỉ đọc trên bản NFC.
        raw = _nfc(raw_view)
    zone = ZONE.search(raw)
    if zone and zone['value'].strip().casefold().replace(' ', '') not in VIETNAM_ZONES:
        return None  # Không tự đổi múi giờ; để AI hoặc sinh viên xử lý.
    candidates = []
    session_evidence = []
    start = _single_point(raw, START)
    end = _single_point(raw, END)
    if start and end:
        for (quote, occurrence, (y, mo, d), (h, mi)), field, role in ((start, 'start_time', 'EVENT_START'),
                                                                        (end, 'end_time', 'EVENT_END')):
            candidates.append(_time_candidate(field, role, quote, occurrence, y, mo, d, h, mi))
            session_evidence.append({'quote': quote, 'occurrence': occurrence})
    else:
        found = _range(raw)
        if not found:
            return None
        quote, occurrence, (y, mo, d), clocks = found
        (h1, m1), (h2, m2) = clocks
        candidates.append(_time_candidate('start_time', 'EVENT_START', quote, occurrence, y, mo, d, h1, m1))
        candidates.append(_time_candidate('end_time', 'EVENT_END', quote, occurrence, y, mo, d, h2, m2))
        session_evidence.append({'quote': quote, 'occurrence': occurrence})
    venue = VENUE.search(raw)
    if venue and not PENDING.search(venue['value']) and len(venue['value'].strip()) <= 300:
        quote = _quote(raw, venue)
        occurrence = _occurrence(raw, quote, venue.start())
        candidates.append({'field': 'location', 'value': venue['value'].strip(), 'session_id': 'S1', 'role': 'LOCATION',
                           'evidence': [{'quote': quote, 'occurrence': occurrence}], 'components': None})
        session_evidence.append({'quote': quote, 'occurrence': occurrence})
    titles = []
    title = _title(raw)
    if title:
        titles.append({'field': 'title', 'value': title, 'session_id': None, 'role': 'TITLE',
                       'evidence': [{'quote': title, 'occurrence': _occurrence(raw, title, raw.find(title))}],
                       'components': None})
    numbers = []
    point_lines = [(line, POINTS.findall(line)) for line in raw.splitlines() if POINTS.search(line)]
    values = {int(value) for _, found in point_lines for value in found}
    if len(values) == 1:
        line = next(line.strip() for line, found in point_lines if found)
        numbers.append({'field': 'points_value', 'value': values.pop(), 'session_id': None, 'role': 'POINTS',
                        'evidence': [{'quote': line, 'occurrence': _occurrence(raw, line, raw.find(line))}],
                        'components': None})
    return {'title_candidates': titles,
            'sessions': [{'session_id': 'S1', 'kind': 'FIXED', 'evidence': session_evidence, 'candidates': candidates}],
            'explicit_numbers': numbers, 'revisions': [], 'issues': []}


def is_source_schedule(raw):
    """Bài từ bảng tin có khối dữ liệu lịch do nguồn công bố."""
    return isinstance(raw, str) and SOURCE_DATA_MARKER in _nfc(raw)
