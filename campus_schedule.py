"""Minute-precision CampusQuest schedule contract, after student review."""
from datetime import datetime
import uuid
import re
from assistant_core import VN


def _interval(value, name):
    errors = []
    parsed = []
    for key in ('start_time', 'end_time'):
        text = value.get(key)
        if not isinstance(text, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}', text):
            errors.append(name + ': thiếu hoặc sai ' + key)
            parsed.append(None)
            continue
        try:
            parsed.append(datetime.strptime(text, '%Y-%m-%dT%H:%M'))
        except ValueError:
            parsed.append(None)
            errors.append(name + ': ngày giờ không hợp lệ')
    if all(parsed) and parsed[1] <= parsed[0]:
        errors.append(name + ': kết thúc phải sau bắt đầu')
    return parsed, errors


def check_schedule_conflict(activity, student_schedule):
    if not isinstance(activity, dict) or not isinstance(student_schedule, dict):
        raise ValueError('Hoạt động và lịch bận phải là đối tượng.')
    (start, end), errors = _interval(activity, 'Hoạt động')
    (busy_start, busy_end), busy_errors = _interval(student_schedule, 'Lịch bận')
    errors += busy_errors
    title = student_schedule.get('title') or 'bận'
    result = {'conflict_id': 'CR-' + uuid.uuid4().hex, 'activity_id': activity.get('activity_id'),
              'schedule_id': student_schedule.get('schedule_id'), 'result': 'UNCERTAIN',
              'overlap_start': None, 'overlap_end': None, 'reason': '; '.join(errors),
              'user_decision': 'DECIDE_LATER', 'checked_at': datetime.now(VN).strftime('%Y-%m-%dT%H:%M')}
    if errors:
        return result
    overlap_start, overlap_end = max(start, busy_start), min(end, busy_end)
    if overlap_start < overlap_end:
        result.update(result='CONFLICT', overlap_start=overlap_start.isoformat(timespec='minutes'),
                      overlap_end=overlap_end.isoformat(timespec='minutes'), reason='Trùng với lịch ' + title)
    else:
        result.update(result='NO_CONFLICT', reason=('Chỉ chạm mốc giờ với lịch ' + title + ', không giao nhau')
                      if overlap_start == overlap_end else 'Không trùng với lịch ' + title)
    return result


def compare_reviewed(payload):
    activity, busy = payload.get('activity'), payload.get('busy')
    if not isinstance(activity, dict) or not isinstance(busy, list) or len(busy) > 300 or any(not isinstance(item, dict) for item in busy):
        raise ValueError('Dữ liệu lịch không hợp lệ.')
    for key in ('confirmed', 'schedule_confirmed'):
        if type(payload.get(key)) is not bool:
            raise ValueError('Cần trạng thái xác nhận hợp lệ.')
    result = {'status': 'insufficient', 'reason': 'Hãy đối chiếu thông tin hoạt động trước khi so lịch.', 'conflicts': [], 'trace': []}
    if not payload['confirmed']:
        return result
    if not payload['schedule_confirmed']:
        result['reason'] = 'Chưa có lịch bận để đối chiếu.' if not busy else 'Hãy rà soát các khoảng bận trước khi so lịch.'
        return result
    if not isinstance(activity.get('title'), str) or not activity['title'].strip():
        result['reason'] = 'Cần tên hoạt động.'
        return result
    if any(flag.get('field') in ('start_time', 'end_time') for flag in activity.get('data_flags', []) if isinstance(flag, dict)):
        result['reason'] = 'Ngày giờ còn thiếu, nhiều buổi hoặc cần xác minh. Hãy chọn và xác nhận buổi cụ thể.'
        return result
    _, errors = _interval(activity, 'Hoạt động')
    results = [check_schedule_conflict(activity, item) for item in busy]
    if errors or any(item['result'] == 'UNCERTAIN' for item in results):
        result['reason'] = '; '.join(errors + [item['reason'] for item in results if item['result'] == 'UNCERTAIN'])
        return result
    conflicts = [item for item in results if item['result'] == 'CONFLICT']
    result.update(status='conflict' if conflicts else 'clear', conflicts=conflicts,
                  reason='Có khoảng trùng với lịch bận.' if conflicts else 'Không trùng với các khoảng bận đã nhập.',
                  trace=['Đã xác nhận dữ liệu', 'So sánh khoảng [bắt đầu, kết thúc)', 'Chưa tính thời gian di chuyển'])
    return result
