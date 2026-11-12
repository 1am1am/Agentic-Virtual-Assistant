"""Điểm rèn luyện (ĐRL) thực nhận và tổng dự kiến — HCMUS, mẫu 24–25.

Cài đặt theo tài liệu "Thuật toán tính điểm rèn luyện thực nhận (HCMUS, mẫu 24–25)":

    awarded = min(điểm quy định, chỗ trống của mục, chỗ trống của tổng 100)

Đầu vào là một ``Activity`` và một ``StudentProfile`` (snake_case theo contract
chung, khóa nối là ``criterion_id`` và ``rule_set``). Đầu ra gồm ``awarded``,
``new_total``, ``label`` (Cộng đủ / Tràn trần / Chưa đủ căn cứ, mở rộng: Trừ điểm),
``cap_type``, ``reason`` để Agent giải thích, ``suggestion`` và xếp loại dự kiến.

Module chỉ dùng thư viện chuẩn, không gọi mạng, không gọi AI và không tự cấp
điểm: kết quả là ước tính để sinh viên lên kế hoạch, cần đối chiếu với kết quả
đánh giá chính thức.
"""
from copy import deepcopy
from datetime import date, datetime
import math
import re

LABEL_FULL = 'Cộng đủ'
LABEL_CAPPED = 'Tràn trần'
LABEL_INSUFFICIENT = 'Chưa đủ căn cứ'
LABEL_PENALTY = 'Trừ điểm'
LABELS = (LABEL_FULL, LABEL_CAPPED, LABEL_INSUFFICIENT, LABEL_PENALTY)

DEFAULT_RULE_SET = 'HCMUS_2020_QD1028'
REQUIRED_EVIDENCE = ('student', 'activity', 'time', 'confirmer', 'role_or_result')
EVIDENCE_NAMES = {'student': 'sinh viên', 'activity': 'hoạt động/thành tích', 'time': 'thời gian',
                  'confirmer': 'đơn vị xác nhận', 'role_or_result': 'vai trò hoặc kết quả'}
DISCIPLINES = ('none', 'khien_trach', 'canh_cao', 'dinh_chi', 'buoc_thoi_hoc')
ACTIVITY_TYPES = ('normal', 'fundraising')
GRADES = ((90, 'Xuất sắc'), (80, 'Tốt'), (65, 'Khá'), (50, 'Trung bình'), (35, 'Yếu'), (-math.inf, 'Kém'))
GRADE_ORDER = [name for _, name in GRADES]
DISCIPLINE_MAX = {'khien_trach': 'Khá', 'canh_cao': 'Trung bình'}
DISCIPLINE_NAMES = {'khien_trach': 'khiển trách', 'canh_cao': 'cảnh cáo'}
LEVELS = ('lop', 'khoa', 'truong', 'dhqg', 'thanh_pho', 'quoc_gia', 'quoc_te')
ROLES = ('btc', 'ctv')
MAX_ITEMS = 300


def _fixed(muc, name, pts, once=False):
    return {'muc': muc, 'name': name, 'kind': 'fixed', 'pts': pts, 'once': once, 'best': False}


def _ladder(muc, name, attr, steps, once=False):
    """steps: (lo, hi, pts) với lo ≤ v < hi."""
    return {'muc': muc, 'name': name, 'kind': 'ladder', 'attr': attr, 'steps': steps, 'once': once, 'best': False}


def _table(muc, name, attr, mapping, once=False, best=False, merge_levels=False):
    return {'muc': muc, 'name': name, 'kind': 'table', 'attr': attr, 'mapping': mapping, 'once': once,
            'best': best, 'merge_levels': merge_levels}


def _table2(muc, name, mapping):
    """Tra theo (role, level); level từ cấp Trường trở lên gộp về ``truong``."""
    return {'muc': muc, 'name': name, 'kind': 'table2', 'mapping': mapping, 'once': False, 'best': False,
            'merge_levels': True}


ORGANIZER = {('btc', 'truong'): 10, ('ctv', 'truong'): 5, ('btc', 'khoa'): 5, ('btc', 'lop'): 5, ('ctv', 'khoa'): 3}
INF = math.inf

# Phụ lục A — khung điểm Sổ tay sinh viên 2024 (QĐ 1028/QĐ-KHTN ngày 04/9/2020).
CRITERIA_2020 = {
    # Mục 1 — Học tập và NCKH (trần 30)
    '1.1': _fixed(1, 'Không vi phạm quy chế đào tạo, quy định thi', 15, once=True),
    '1.2': _ladder(1, 'ĐTB tích lũy học kỳ', 'gpa', ((5.0, 6.5, 5), (6.5, 8.0, 7), (8.0, 9.0, 10), (9.0, 10.0 + 1e-9, 15)), once=True),
    '1.3': _fixed(1, 'Giữ xếp loại Xuất sắc so với học kỳ trước', 5, once=True),
    '1.4': _ladder(1, 'Tăng ĐTB so với học kỳ trước', 'gpa_delta', ((0.1, 0.2, 2), (0.2, 0.4, 4), (0.4, 0.6, 6), (0.6, 0.8, 8), (0.8, INF, 10)), once=True),
    '1.5': _fixed(1, 'Tác giả đề tài NCKH (từ cấp Khoa)', 15),
    '1.6': _fixed(1, 'Tham gia cuộc thi học thuật từ cấp Khoa (xong vòng đầu)', 5),
    '1.7': _table(1, 'Ban tổ chức cuộc thi học thuật cấp Khoa trở lên', 'role', {'btc': 10, 'ctv': 5}),
    '1.8': _fixed(1, 'Sinh hoạt thường xuyên CLB học thuật, phòng thí nghiệm, thư viện', 5, once=True),
    '1.9': _fixed(1, 'Tham gia/tổ chức sinh hoạt, hội thảo học thuật, kỹ năng, hướng nghiệp', 5),
    # Mục 2 — Nội quy, quy chế (trần 20)
    '2.1': _fixed(2, 'Không vi phạm nội quy, quy chế (không gồm 1.1)', 15, once=True),
    '2.2': _fixed(2, 'Đánh giá trên 50% số môn đã đăng ký', 5, once=True),
    '2.3': _fixed(2, 'Tham gia đợt khảo sát, điều tra xã hội (trừ 2.2)', 5),
    # Mục 3 — Chính trị – xã hội, văn hóa, thể thao, phòng chống tệ nạn (trần 25)
    '3.1': _table(3, 'Cuộc thi lý luận, lịch sử, văn hóa-văn nghệ, thể thao', 'level', {'truong': 10, 'khoa': 5}, merge_levels=True),
    '3.2': _fixed(3, 'Giấy chứng nhận danh hiệu sức khỏe thể chất', 5),
    '3.3': _fixed(3, 'Tham gia đợt huy động lực lượng cấp Trường/Khoa', 5),
    '3.4': _fixed(3, 'Thành viên tích cực CLB sở thích từ cấp Khoa, đội giữ an ninh trật tự', 5),
    '3.5': _fixed(3, 'Tham gia hoạt động cấp lớp (có xác nhận)', 5),
    '3.6': _fixed(3, 'Thành viên đội tuyển cấp Trường trở lên', 15),
    '3.7': _fixed(3, 'Không vi phạm hoặc che giấu tệ nạn xã hội', 10, once=True),
    '3.8': _fixed(3, 'Tư vấn tuyển sinh, ngày hội việc làm từ cấp Khoa', 5),
    '3.9': _fixed(3, 'Cuộc thi tìm hiểu lịch sử Trường, đoàn thể', 5),
    '3.10': _fixed(3, 'Đóng góp ý kiến văn bản, đối thoại với lãnh đạo', 5),
    '3.11': _fixed(3, 'Tác giả sản phẩm truyền thông quảng bá Trường/ĐHQG', 15),
    '3.12': _fixed(3, 'Đại biểu chính thức giao lưu khu vực/quốc tế do Trường/ĐHQG tuyển chọn', 15),
    '3.13': _fixed(3, 'Đại biểu giao lưu quốc tế tự ứng tuyển', 10),
    '3.14': _table2(3, 'Ban tổ chức các hoạt động 3.1–3.13', ORGANIZER),
    # Mục 4 — Cộng đồng (trần 25)
    '4.1': _fixed(4, 'Không vi phạm pháp luật', 10, once=True),
    '4.2': _fixed(4, 'Hiến máu tình nguyện (có giấy chứng nhận)', 10),
    '4.3': _ladder(4, 'Tình nguyện viên', 'duration_hours', ((1e-9, 24, 5), (24, 168, 10), (168, INF, 15))),
    '4.4': _table2(4, 'Ban tổ chức hoạt động tình nguyện', ORGANIZER),
    '4.5': _fixed(4, 'Tham gia đợt quyên góp', 3),
    '4.6': _fixed(4, 'Cuộc thi, chương trình tuyên truyền pháp luật, phòng chống tệ nạn, dịch bệnh', 10),
    '4.7': _fixed(4, 'Hoàn thành tốt nhiệm vụ trong Ban cán sự lớp cả năm học', 10, once=True),
    '4.8': _fixed(4, 'Đoàn viên hoàn thành xuất sắc / Đảng viên hoàn thành tốt nhiệm vụ', 10, once=True),
    # Mục 5 — Khuyến khích (trần 30)
    '5.1': _table(5, 'Thành tích đặc biệt (chỉ tính hình thức cao nhất)', 'form', {
        'hc_quoc_te': 20, 'hc_quoc_gia': 15, 'bk_dhqg_ubnd': 15, 'bk_doan_the': 10,
        'gk_hieu_truong': 10, 'gk_co_so': 5}, best=True),
    '5.2': _table(5, 'Giải cuộc thi từ cấp Khoa (chỉ giải cao nhất)', 'result', {
        'vo_dich': 5, 'dac_biet': 5, 'nhat': 5, 'nhi': 3, 'ba': 3, 'khuyen_khich': 3, 'giai_phu': 3}, best=True),
    '5.3': _fixed(5, 'Thành viên đội tuyển Olympic/học thuật cấp thành trở lên', 15),
    '5.4': _fixed(5, 'Tác giả bài báo tạp chí/hội thảo quốc tế', 25),
    '5.5': _fixed(5, 'Tác giả bài báo tạp chí trong nước/hội thảo quốc gia', 15),
    '5.6': _fixed(5, 'Giải thưởng của tổ chức chính phủ, phi chính phủ, đa quốc gia', 10),
    '5.7': _fixed(5, 'Học bổng vượt khó', 10, once=True),
    '5.8': _fixed(5, 'Mồ côi cả cha lẫn mẹ', 20, once=True),
    '5.9': _fixed(5, 'Sinh viên khuyết tật, khó khăn đi lại và sinh hoạt', 10, once=True),
    '5.10': _fixed(5, 'Hộ nghèo, hộ cận nghèo được hưởng chính sách', 10, once=True),
    '5.11': _fixed(5, 'Được miễn giảm học phí', 10, once=True),
    # Mục 6 — Điểm trừ (không giới hạn)
    '6.1': _fixed(6, 'Không tham gia/cung cấp thông tin sai khi khai báo, điều tra xã hội', -5),
    '6.2': _fixed(6, 'Không khai báo, xác nhận ngoại trú', -15, once=True),
    '6.3': _fixed(6, 'Không hoàn thành nhiệm vụ Ban cán sự lớp, cán bộ Đoàn-Hội', -5),
    '6.4': _table(6, 'Tuần sinh hoạt công dân', 'status', {'khong_tham_gia': -20, 'khong_dat': -10}),
    '6.5': _fixed(6, 'Bị kỷ luật khiển trách', -10, once=True),
    '6.6': _fixed(6, 'Bị kỷ luật cảnh cáo', -20, once=True),
}

# Slide "điểm mới dự kiến" của OSA@HCMUS: chỉ có trần từng mục, chưa có điểm
# từng hoạt động. Tiêu chí dạng "<mục>.<chữ>" dùng điểm do BTC công bố.
DRAFT_NAMES = {'1': 'Học tập', '2': 'Pháp luật, nội quy, quy chế',
               '3': 'Chính trị – xã hội, văn hóa, thể thao, phòng chống tệ nạn',
               '4': 'Công dân trong quan hệ cộng đồng', '5': 'Cán bộ lớp, đoàn thể và thành tích'}
CRITERIA_DRAFT = {
    '3.b': {'muc': 3, 'name': 'Tình nguyện, công ích', 'kind': 'declared', 'once': False, 'best': False},
    '4.a': {'muc': 4, 'name': 'Hoạt động cộng đồng', 'kind': 'declared', 'once': False, 'best': False},
}

RULESETS = {
    'HCMUS_2020_QD1028': {
        'name': 'Quy chế ĐRL 24–25 (QĐ 1028/QĐ-KHTN)',
        'caps': {1: 30, 2: 20, 3: 25, 4: 25, 5: 30},
        'muc_names': {1: 'Học tập và NCKH', 2: 'Nội quy, quy chế',
                      3: 'Chính trị – xã hội, văn hóa, thể thao, phòng chống tệ nạn',
                      4: 'Cộng đồng', 5: 'Khuyến khích', 6: 'Điểm trừ'},
        'total_cap': 100, 'criteria': CRITERIA_2020, 'pattern': None,
        'rejected_types': frozenset(),
    },
    'HCMUS_DRAFT_2026': {
        'name': 'Bộ điểm mới dự kiến (OSA@HCMUS)',
        'caps': {1: 20, 2: 25, 3: 20, 4: 15, 5: 20},
        'muc_names': {int(key): value for key, value in DRAFT_NAMES.items()},
        'total_cap': 100, 'criteria': CRITERIA_DRAFT, 'pattern': re.compile(r'^([1-5])\.([a-z])$'),
        'rejected_types': frozenset({'fundraising'}),
    },
}


# ---------------------------------------------------------------- helpers

def _number(value, name, *, allow_none=False):
    if value is None and allow_none:
        return None
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(name + ' phải là số hữu hạn.')
    return value


def _clean(value):
    """Hiển thị 72.0 thành 72; giữ số lẻ có ý nghĩa."""
    if value is None:
        return None
    value = round(value, 4)
    return int(value) if float(value).is_integer() else value


def _clamp(value, low, high):
    return max(low, min(high, value))


def _date(value, name):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?)?', value):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            pass
    raise ValueError(name + ' phải có dạng YYYY-MM-DD.')


def _vn(day):
    return day.strftime('%d/%m/%Y')


def _str_set(value, name):
    if value is None:
        return set()
    if not isinstance(value, (list, tuple, set, frozenset)) or len(value) > 1000:
        raise ValueError(name + ' phải là danh sách.')
    if any(not isinstance(item, str) or len(item) > 300 for item in value):
        raise ValueError(name + ' chỉ chứa chuỗi ngắn.')
    return set(value)


def grade_of(total):
    if total is None:
        return None
    return next(name for low, name in GRADES if total >= low)


def ruleset(rule_set):
    if rule_set not in RULESETS:
        raise ValueError('rule_set không được hỗ trợ.')
    return RULESETS[rule_set]


def find_criterion(rules, criterion_id):
    if not isinstance(criterion_id, str):
        return None
    crit = rules['criteria'].get(criterion_id)
    if crit is None and rules['pattern'] is not None:
        match = rules['pattern'].match(criterion_id)
        if match:
            crit = {'muc': int(match[1]), 'name': 'Tiêu chí dự kiến thuộc mục ' + match[1] + ' (' +
                    DRAFT_NAMES[match[1]] + ')', 'kind': 'declared', 'once': False, 'best': False}
    return crit


def normalize_profile(profile):
    """Kiểm tra kiểu dữ liệu và trả bản sao chuẩn hóa của StudentProfile."""
    if not isinstance(profile, dict):
        raise ValueError('StudentProfile phải là đối tượng.')
    rule_set = profile.get('rule_set', DEFAULT_RULE_SET)
    rules = ruleset(rule_set)
    raw_scores = profile.get('scores') or {}
    if not isinstance(raw_scores, dict):
        raise ValueError('scores phải là map mục 1..5 → điểm.')
    scores = {}
    for key, value in raw_scores.items():
        try:
            muc = int(key)
        except (TypeError, ValueError):
            raise ValueError('Mục điểm phải là 1..5.') from None
        if muc not in rules['caps'] or str(key) != str(muc):
            raise ValueError('Mục điểm phải là 1..5.')
        scores[muc] = _number(value, 'Điểm mục ' + str(muc))
    scores = {m: scores.get(m, 0) for m in rules['caps']}
    penalty = _number(profile.get('penalty', 0), 'penalty')
    if penalty > 0:
        raise ValueError('penalty là tổng điểm trừ, phải ≤ 0.')
    discipline = profile.get('discipline', 'none') or 'none'
    if discipline not in DISCIPLINES:
        raise ValueError('discipline không hợp lệ.')
    on_leave = profile.get('on_leave', False)
    if type(on_leave) is not bool:
        raise ValueError('on_leave phải là true/false.')
    best = profile.get('best_points') or {}
    if not isinstance(best, dict) or len(best) > 1000:
        raise ValueError('best_points phải là map.')
    for key, value in best.items():
        if not isinstance(key, str):
            raise ValueError('best_points phải có khóa là chuỗi.')
        _number(value, 'best_points')
    start = _date(profile.get('window_start'), 'window_start')
    end = _date(profile.get('window_end'), 'window_end')
    if start and end and end < start:
        raise ValueError('window_end phải sau window_start.')
    student_id = profile.get('student_id')
    if student_id is not None and (not isinstance(student_id, str) or len(student_id) > 64):
        raise ValueError('student_id không hợp lệ.')
    return {'student_id': student_id, 'rule_set': rule_set, 'scores': scores, 'penalty': penalty,
            'window_start': start, 'window_end': end,
            'counted_once': _str_set(profile.get('counted_once'), 'counted_once'),
            'counted_activity_ids': _str_set(profile.get('counted_activity_ids'), 'counted_activity_ids'),
            'best_points': dict(best), 'discipline': discipline, 'on_leave': on_leave}


def normalize_activity(activity):
    if not isinstance(activity, dict):
        raise ValueError('Activity phải là đối tượng.')
    act_id = activity.get('id')
    if not isinstance(act_id, str) or not act_id or len(act_id) > 300:
        raise ValueError('Activity cần id dạng chuỗi.')
    name = activity.get('name') or act_id
    if not isinstance(name, str) or len(name) > 300:
        raise ValueError('Tên hoạt động tối đa 300 ký tự.')
    crit_id = activity.get('criterion_id')
    if crit_id is not None and (not isinstance(crit_id, str) or len(crit_id) > 20):
        raise ValueError('criterion_id phải là chuỗi ngắn, ví dụ 4.3.')
    attrs = activity.get('attrs') or {}
    if not isinstance(attrs, dict) or len(attrs) > 30:
        raise ValueError('attrs phải là đối tượng.')
    for key, value in attrs.items():
        if not isinstance(key, str) or not (value is None or isinstance(value, str) and len(value) <= 100 or
                                             type(value) in (int, float) and math.isfinite(value)):
            raise ValueError('Thuộc tính attrs không hợp lệ.')
    activity_type = activity.get('activity_type', 'normal') or 'normal'
    if activity_type not in ACTIVITY_TYPES:
        raise ValueError('activity_type phải là normal hoặc fundraising.')
    key = activity.get('achievement_key')
    if key is not None and (not isinstance(key, str) or len(key) > 300):
        raise ValueError('achievement_key không hợp lệ.')
    return {'id': act_id, 'name': name, 'criterion_id': crit_id,
            'date': _date(activity.get('date'), 'date'), 'attrs': attrs,
            'evidence': _str_set(activity.get('evidence'), 'evidence'),
            'points': _number(activity.get('points'), 'points', allow_none=True),
            'activity_type': activity_type, 'achievement_key': key}


def lookup_points(crit, act):
    """TRA_ĐIỂM: trả điểm quy định hoặc None khi chưa xác định được."""
    kind = crit['kind']
    if kind == 'fixed':
        return crit['pts']
    if kind == 'declared':
        return act['points']
    attrs = act['attrs']

    def level(value):
        if crit.get('merge_levels') and value in LEVELS and LEVELS.index(value) >= LEVELS.index('truong'):
            return 'truong'
        return value
    if kind == 'ladder':
        value = attrs.get(crit['attr'])
        if type(value) not in (int, float) or not math.isfinite(value):
            return None
        return next((pts for lo, hi, pts in crit['steps'] if lo <= value < hi), None)
    if kind == 'table':
        value = attrs.get(crit['attr'])
        return crit['mapping'].get(level(value)) if isinstance(value, str) else None
    if kind == 'table2':
        role, lvl = attrs.get('role'), attrs.get('level')
        if not isinstance(role, str) or not isinstance(lvl, str):
            return None
        return crit['mapping'].get((role, level(lvl)))
    return None


def _apply_discipline(total, discipline):
    grade = grade_of(total)
    if grade is None or discipline not in DISCIPLINE_MAX:
        return grade, None
    ceiling = DISCIPLINE_MAX[discipline]
    if GRADE_ORDER.index(grade) < GRADE_ORDER.index(ceiling):
        note = ('Xếp loại theo điểm là ' + grade + ' nhưng đang bị kỷ luật ' + DISCIPLINE_NAMES[discipline] +
                ' nên tối đa ' + ceiling + '.')
        return ceiling, note
    return grade, None


def _suggest(caps, scores, exclude):
    rooms = [(caps[k] - scores[k], k) for k in caps if k != exclude and caps[k] - scores[k] > 0]
    if not rooms:
        return None
    room, muc = max(rooms, key=lambda item: (item[0], -item[1]))
    return {'muc': muc, 'room': _clean(room)}


# ---------------------------------------------------------------- algorithm

def estimate(activity, profile, *, planning=False):
    """HÀM tinh_diem(act, prof) theo pseudocode.

    ``planning=True`` dùng cho hoạt động sinh viên *định* tham gia: chưa có minh
    chứng nên bỏ qua kiểm tra minh chứng, nhưng ghi chú danh sách cần nộp.
    """
    act = normalize_activity(activity)
    prof = normalize_profile(profile)
    rules = ruleset(prof['rule_set'])
    caps, tcap = rules['caps'], rules['total_cap']
    score = {m: _clamp(prof['scores'][m], 0, caps[m]) for m in caps}
    raw_now = sum(score.values()) + prof['penalty']
    total_now = _clamp(raw_now, 0, tcap)
    crit = find_criterion(rules, act['criterion_id'])
    notes = []
    result = {'activity_id': act['id'], 'rule_set': prof['rule_set'], 'criterion_id': act['criterion_id'],
              'criterion_name': crit['name'] if crit else None, 'awarded': 0, 'total_before': _clean(total_now),
              'new_total': _clean(total_now), 'label': LABEL_INSUFFICIENT, 'cap_type': [], 'reason': '',
              'muc': crit['muc'] if crit else None, 'points': None,
              'new_scores': {m: _clean(v) for m, v in score.items()}, 'new_penalty': _clean(prof['penalty']),
              'suggestion': None, 'grade': None, 'grade_note': None, 'planning': planning, 'notes': notes}

    def finish(label, reason, **changes):
        result.update(label=label, reason=reason, **changes)
        result['grade'], result['grade_note'] = _apply_discipline(result['new_total'], prof['discipline'])
        if result['grade_note']:
            result['reason'] = (result['reason'] + ' ' + result['grade_note']).strip()
        return result

    # 1. Trạng thái sinh viên
    if prof['on_leave']:
        return finish(LABEL_INSUFFICIENT, 'Sinh viên nghỉ học tạm thời trong học kỳ: ĐRL cố định 50 điểm.',
                      new_total=50)
    if prof['discipline'] in ('dinh_chi', 'buoc_thoi_hoc'):
        return finish(LABEL_INSUFFICIENT, 'Sinh viên đang bị đình chỉ hoặc buộc thôi học: không được đánh giá ĐRL.',
                      new_total=None)

    # 2. Kiểm tra căn cứ (gặp lỗi nào là dừng, awarded = 0)
    if act['id'] in prof['counted_activity_ids']:
        return finish(LABEL_INSUFFICIENT, 'Hoạt động này đã được ghi nhận trước đó (mỗi hoạt động chỉ tính một lần).')
    if act['activity_type'] in rules['rejected_types']:
        return finish(LABEL_INSUFFICIENT, 'Bộ quy chế ' + rules['name'] + ' không ghi nhận hoạt động quyên góp gây quỹ.')
    start, end = prof['window_start'], prof['window_end']
    if start or end:
        if act['date'] is None:
            return finish(LABEL_INSUFFICIENT, 'Chưa có ngày diễn ra hoạt động để đối chiếu thời gian đánh giá.')
        if (start and act['date'] < start) or (end and act['date'] > end):
            span = (_vn(start) if start else '…') + '–' + (_vn(end) if end else '…')
            return finish(LABEL_INSUFFICIENT, 'Hoạt động ngày ' + _vn(act['date']) +
                          ' nằm ngoài thời gian đánh giá (' + span + ').')
    else:
        notes.append('Chưa có thời gian đánh giá của học kỳ nên chưa đối chiếu ngày hoạt động.')
    missing = [key for key in REQUIRED_EVIDENCE if key not in act['evidence']]
    if planning:
        if missing:
            notes.append('Khi nộp minh chứng cần đủ: ' + ', '.join(EVIDENCE_NAMES[k] for k in missing) + '.')
    elif missing:
        return finish(LABEL_INSUFFICIENT, 'Minh chứng thiếu thông tin tối thiểu: ' +
                      ', '.join(EVIDENCE_NAMES[k] for k in missing) + '.')
    if crit is None:
        if act['criterion_id'] is None:
            return finish(LABEL_INSUFFICIENT, 'Chưa chọn tiêu chí ĐRL cho hoạt động.')
        return finish(LABEL_INSUFFICIENT, 'Tiêu chí ' + act['criterion_id'] + ' không có trong ' + rules['name'] + '.')

    # 3. Điểm quy định
    pts = lookup_points(crit, act)
    if pts is None:
        if crit['kind'] == 'declared':
            reason = ('Chưa xác định được điểm: bộ quy chế này chưa có bảng điểm chi tiết và hoạt động chưa công bố điểm.')
        else:
            reason = 'Chưa xác định được điểm: thiếu hoặc sai thuộc tính để tra bảng điểm tiêu chí ' + act['criterion_id'] + '.'
        return finish(LABEL_INSUFFICIENT, reason)
    m = crit['muc']
    result['points'] = _clean(pts)

    # 4. Giới hạn theo tiêu chí
    if crit['once'] and act['criterion_id'] in prof['counted_once']:
        if m in caps and total_now < tcap:
            result['suggestion'] = _suggest(caps, score, m)
        return finish(LABEL_CAPPED, 'Tiêu chí ' + act['criterion_id'] + ' chỉ tính một lần mỗi học kỳ và đã được tính.',
                      cap_type=['tieu_chi'])
    pts_eff = pts
    if crit['best'] and act['achievement_key'] is not None:
        previous = prof['best_points'].get(act['achievement_key'], 0)
        pts_eff = max(0, pts - previous)
        if pts_eff == 0:
            if m in caps and total_now < tcap:
                result['suggestion'] = _suggest(caps, score, m)
            return finish(LABEL_CAPPED, 'Thành tích này đã được tính ở mức ' + str(_clean(previous)) +
                          ' điểm; chỉ tính mức cao nhất nên không cộng thêm.', cap_type=['tieu_chi'])

    # 5a. Điểm trừ (mục 6): không bị trần mục
    if m == 6 or pts_eff < 0:
        total_new = _clamp(raw_now + pts_eff, 0, tcap)
        awarded = total_new - total_now
        reason = 'Bị trừ ' + str(_clean(-pts_eff)) + ' điểm (tiêu chí ' + act['criterion_id'] + \
                 '); điểm trừ không bị giới hạn trần mục.'
        if awarded > pts_eff:
            reason += ' Tổng ĐRL không xuống dưới 0 nên chỉ giảm ' + str(_clean(-awarded)) + ' điểm.'
        return finish(LABEL_PENALTY, reason, awarded=_clean(awarded), new_total=_clean(total_new),
                      new_penalty=_clean(prof['penalty'] + pts_eff), muc=6)

    # 5b. Điểm cộng: trần mục rồi trần tổng
    room = max(0, caps[m] - score[m])
    gain = min(pts_eff, room)
    total_new = _clamp(raw_now + gain, 0, tcap)
    awarded = total_new - total_now
    score[m] = score[m] + gain
    causes = []
    if gain < pts_eff:
        causes.append('muc')
    if awarded < gain:
        causes.append('tong')
    result.update(new_scores={k: _clean(v) for k, v in score.items()})
    best_note = ''
    if pts_eff != pts:
        best_note = ' (chỉ cộng phần chênh lệch so với mức ' + str(_clean(pts - pts_eff)) + ' đã tính)'
    if not causes:
        return finish(LABEL_FULL, 'Cộng đủ ' + str(_clean(awarded)) + ' điểm vào mục ' + str(m) + best_note + '.',
                      awarded=_clean(awarded), new_total=_clean(total_new))
    why = []
    if 'muc' in causes:
        why.append('mục ' + str(m) + (' đã đầy (' + str(_clean(score[m])) + '/' + str(caps[m]) + ')' if room == 0
                                       else ' chỉ còn ' + str(_clean(room)) + '/' + str(caps[m]) + ' điểm trống'))
    if 'tong' in causes:
        if raw_now + gain > tcap:
            why.append('tổng ĐRL chỉ còn ' + str(_clean(max(0, tcap - total_now))) + ' điểm để đạt trần ' + str(tcap))
        else:
            why.append('điểm trừ đang kéo tổng ĐRL về 0')
    reason = 'Thực nhận ' + str(_clean(awarded)) + ' trên ' + str(_clean(pts_eff)) + ' điểm vì ' + ' và '.join(why) + '.'
    if total_new < tcap:
        result['suggestion'] = _suggest(caps, score, m)
        if result['suggestion']:
            s = result['suggestion']
            reason += ' Gợi ý: mục ' + str(s['muc']) + ' còn ' + str(s['room']) + ' điểm trống.'
    return finish(LABEL_CAPPED, reason, awarded=_clean(awarded), new_total=_clean(total_new), cap_type=causes)


def apply_result(profile, activity, result):
    """Cập nhật hồ sơ khi sinh viên thực sự được ghi nhận hoạt động."""
    prof = normalize_profile(profile)
    act = normalize_activity(activity)
    updated = deepcopy(profile)
    if result.get('label') == LABEL_INSUFFICIENT:
        return updated
    rules = ruleset(prof['rule_set'])
    crit = find_criterion(rules, act['criterion_id'])
    updated['scores'] = {str(m): v for m, v in result['new_scores'].items()}
    updated['penalty'] = result['new_penalty']
    updated['counted_activity_ids'] = sorted(prof['counted_activity_ids'] | {act['id']})
    once = set(prof['counted_once'])
    if crit and crit['once']:
        once.add(act['criterion_id'])
    updated['counted_once'] = sorted(once)
    best = dict(prof['best_points'])
    if crit and crit['best'] and act['achievement_key'] is not None and result.get('points') is not None:
        best[act['achievement_key']] = max(best.get(act['achievement_key'], 0), result['points'])
    updated['best_points'] = best
    return updated


def plan(profile, activities, *, planning=True):
    """Ước tính lần lượt nhiều hoạt động; mỗi hoạt động thấy hồ sơ sau hoạt động trước."""
    if not isinstance(activities, list) or len(activities) > MAX_ITEMS:
        raise ValueError('Danh sách hoạt động tối đa ' + str(MAX_ITEMS) + ' mục.')
    current = deepcopy(profile)
    start = normalize_profile(current)
    rules = ruleset(start['rule_set'])
    total_before = _clamp(sum(_clamp(start['scores'][m], 0, rules['caps'][m]) for m in rules['caps']) + start['penalty'],
                          0, rules['total_cap'])
    ordered = sorted(enumerate(activities), key=lambda pair: (
        str(pair[1].get('date') or '9999') if isinstance(pair[1], dict) else '9999', pair[0]))
    items = []
    for _, activity in ordered:
        result = estimate(activity, current, planning=planning)
        current = apply_result(current, activity, result)
        items.append(result)
    final = normalize_profile(current)
    if final['on_leave']:
        total = 50
    elif final['discipline'] in ('dinh_chi', 'buoc_thoi_hoc'):
        total = None
    else:
        total = _clamp(sum(_clamp(final['scores'][m], 0, rules['caps'][m]) for m in rules['caps']) + final['penalty'],
                       0, rules['total_cap'])
    grade, note = _apply_discipline(total, final['discipline'])
    return {'rule_set': start['rule_set'], 'items': items, 'total_before': _clean(total_before),
            'final_total': _clean(total), 'gained': None if total is None else _clean(total - total_before),
            'final_grade': grade, 'grade_note': note, 'profile': current}


def catalog(rule_set=DEFAULT_RULE_SET):
    """Danh sách tiêu chí cho giao diện chọn tiêu chí và thuộc tính."""
    rules = ruleset(rule_set)
    attrs = {'ladder': lambda c: [c['attr']], 'table': lambda c: [c['attr']], 'table2': lambda c: ['role', 'level'],
             'fixed': lambda c: [], 'declared': lambda c: ['points']}
    items = []
    for crit_id, crit in rules['criteria'].items():
        item = {'id': crit_id, 'muc': crit['muc'], 'name': crit['name'], 'kind': crit['kind'],
                'once': crit['once'], 'best': crit['best'], 'attrs': attrs[crit['kind']](crit)}
        if crit['kind'] == 'fixed':
            item['points'] = crit['pts']
        if crit['kind'] == 'table':
            item['options'] = sorted(crit['mapping'])
        if crit['kind'] == 'ladder':
            item['steps'] = [[lo, None if hi == INF else round(hi, 4), pts] for lo, hi, pts in crit['steps']]
        items.append(item)
    return {'rule_set': rule_set, 'name': rules['name'], 'caps': {str(k): v for k, v in rules['caps'].items()},
            'muc_names': {str(k): v for k, v in rules['muc_names'].items()}, 'total_cap': rules['total_cap'],
            'declared_pattern': rules['pattern'].pattern if rules['pattern'] else None,
            'rejected_types': sorted(rules['rejected_types']), 'levels': list(LEVELS), 'roles': list(ROLES),
            'evidence': list(REQUIRED_EVIDENCE), 'criteria': items}


def _jsonable(result):
    """Đổi khóa số của new_scores thành chuỗi để trả JSON ổn định."""
    out = dict(result)
    if isinstance(out.get('new_scores'), dict):
        out['new_scores'] = {str(k): v for k, v in out['new_scores'].items()}
    return out


def api_estimate(payload):
    planning = payload.get('planning', True)
    if type(planning) is not bool:
        raise ValueError('planning phải là true/false.')
    return _jsonable(estimate(payload.get('activity'), payload.get('profile'), planning=planning))


def api_plan(payload):
    planning = payload.get('planning', True)
    if type(planning) is not bool:
        raise ValueError('planning phải là true/false.')
    result = plan(payload.get('profile'), payload.get('activities'), planning=planning)
    result['items'] = [_jsonable(item) for item in result['items']]
    return result
