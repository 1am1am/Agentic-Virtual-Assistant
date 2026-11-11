"""Conservative deterministic rules, not a trained AI. No network or storage.

Only labeled source statements are understood; unknowns remain null. Dates in
announcements are local Vietnam time. All extracted values require human review.
"""
import re
from datetime import datetime, timedelta, timezone

VN = timezone(timedelta(hours=7))
DATE = r'(?<!\d)(\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})(?!\d)'
TIME = r'(?<!\d)(\d{1,2})[:h](\d{2})(?!\d)'
EXCLUDED = r'đăng ký|registration|deadline|check[ -]?in|tập trung|hạn chót'


from urllib.parse import urlsplit


def _string(value, name, limit, nullable=False):
    if nullable and value is None:
        return
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f'{name} must be a string of at most {limit} characters')


def validate_extraction(text, source_url=''):
    _string(text, 'text', 20000)
    _string(source_url, 'source_url', 2048)
    if source_url:
        try:
            url = urlsplit(source_url)
            if (url.scheme not in ('http', 'https') or not url.hostname or url.username
                    or url.password or any(c.isspace() or ord(c) < 32 for c in source_url)):
                raise ValueError()
            _ = url.port
        except ValueError:
            raise ValueError('source_url must be an absolute http(s) URL without credentials') from None


def extract_announcement(text, source_url=''):
    """Extract supported labeled statements, retaining source lines as evidence."""
    validate_extraction(text, source_url)
    result = dict.fromkeys(('title', 'start', 'end', 'location'))
    result.update(source_url=source_url, evidence={}, warnings=[], engine='rules',
                  requires_review=True, trace=['rules: manual text only; review required'])
    candidates = {key: [] for key in ('title', 'start', 'end', 'location')}
    blocked = set()
    for line in text.splitlines():
        for key, labels in (('title', 'Tên hoạt động|Tên sự kiện|Tiêu đề|Title|Event'),
                            ('location', 'Địa điểm|Location|Venue')):
            match = re.match(r'^\s*(?:' + labels + r')\s*:\s*(.+?)\s*$', line, re.I)
            if match:
                _string(match[1], key, 300)
                candidates[key].append((match[1], line))
        label = re.match(r'^\s*(Bắt đầu|Kết thúc|Start|End|Thời gian|Time)\s*:', line, re.I)
        if not label:
            continue
        key = label[1].casefold()
        fields = ['end'] if key in ('kết thúc', 'end') else ['start']
        if key in ('thời gian', 'time'):
            fields.append('end')
        dates = re.findall(DATE, line)
        times = re.findall(TIME, line)
        if (re.search(EXCLUDED, line, re.I) or len(dates) != 1
                or not times or len(times) > len(fields)):
            blocked.update(fields)
            result['warnings'].append('Ambiguous or incomplete time: ' + line)
            continue
        try:
            date = datetime.strptime(dates[0], '%d/%m/%Y' if '/' in dates[0] else '%Y-%m-%d')
            values = [date.replace(hour=int(h), minute=int(m), tzinfo=VN).isoformat() for h, m in times]
        except ValueError:
            blocked.update(fields)
            result['warnings'].append('Invalid date/time: ' + line)
            continue
        for field, value in zip(fields, values):
            candidates[field].append((value, line))
    for field, items in candidates.items():
        unique = {value for value, _ in items}
        if field in blocked or len(unique) > 1:
            result['warnings'].append('Conflicting/ambiguous: ' + field)
            if items:
                result['evidence'][field] = '\n'.join(line for _, line in items)
        elif items:
            result[field] = items[0][0]
            result['evidence'][field] = items[0][1]
    durations = []
    for line in text.splitlines():
        match = re.match(r'^\s*(?:Thời lượng|Duration)\s*:\s*(.+?)\s*$', line, re.I)
        if match:
            value = match[1]
            parts = re.findall(r'(\d+)\s*(giờ|phút|hours?|minutes?)\b', value, re.I)
            remainder = re.sub(r'\d+\s*(?:giờ|phút|hours?|minutes?)\b', '', value, flags=re.I).strip()
            minutes = sum(int(n) * (60 if unit.casefold() in ('giờ', 'hour', 'hours') else 1) for n, unit in parts)
            durations.append((minutes if parts and not remainder and minutes > 0 else None, line))
    if durations and result['start'] and not candidates['end'] and 'end' not in blocked:
        amounts = {amount for amount, _ in durations}
        if len(amounts) == 1 and None not in amounts:
            try:
                result['end'] = (datetime.fromisoformat(result['start']) + timedelta(minutes=durations[0][0])).isoformat()
                result['evidence']['end'] = result['evidence']['start'] + '\n' + durations[0][1]
                result['trace'].append('Derived end = explicit start + explicit duration')
            except (OverflowError, ValueError):
                result['warnings'].append('Invalid duration')
        else:
            result['warnings'].append('Conflicting/invalid duration')
    if result['start'] and result['end'] and result['end'] <= result['start']:
        result['end'] = None
        result['warnings'].append('Invalid interval: end must follow start; no overnight guess')
    result['warnings'].extend('Missing: ' + key for key in candidates if result[key] is None)
    return result


def _aware(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)', value):
        raise ValueError('Expected timezone-aware ISO datetime')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return parsed.astimezone(VN)


def _interval(item):
    start, end = _aware(item.get('start')), _aware(item.get('end'))
    if end <= start:
        raise ValueError('End must be later than start')
    return start, end


def check_schedule(event, busy, schedule_confirmed=False):
    """Compare reviewed half-open intervals; never assume an unprovided schedule."""
    if not isinstance(event, dict):
        raise ValueError('event must be an object')
    if not isinstance(busy, list) or len(busy) > 300:
        raise ValueError('busy must be a list of at most 300 objects')
    if type(schedule_confirmed) is not bool:
        raise ValueError('schedule_confirmed must be boolean')
    for key in ('confirmed', 'time_confirmed'):
        if type(event.get(key, False)) is not bool:
            raise ValueError(key + ' must be boolean')
    for item in [event] + busy:
        if not isinstance(item, dict):
            raise ValueError('Each calendar item must be an object')
        for key in ('title', 'location'):
            _string(item.get(key), key, 300, nullable=True)
        for key in ('start', 'end'):
            _string(item.get(key), key, 64, nullable=True)
        if 'id' in item:
            _string(item['id'], 'id', 300)
    result = dict(status='insufficient', reason='Review event, time and complete busy schedule first',
                  conflicts=[], warnings=['No travel-time or attendance guarantee'],
                  trace=['Validate review gates and timezone-aware intervals'])
    if not event.get('confirmed') or not event.get('time_confirmed') or not schedule_confirmed:
        return result
    try:
        start, end = _interval(event)
    except ValueError:
        result['reason'] = 'Event requires a complete valid timezone-aware interval'
        return result
    try:
        intervals = [(item, *_interval(item)) for item in busy]
    except (ValueError, OverflowError):
        result['reason'] = 'A busy interval is missing or invalid; review the complete schedule'
        return result
    for item, busy_start, busy_end in intervals:
        if start < busy_end and busy_start < end:
            result['conflicts'].append(dict(id=item.get('id', ''), title=item.get('title'),
                start=item['start'], end=item['end'], overlap_start=max(start, busy_start).isoformat(),
                overlap_end=min(end, busy_end).isoformat()))
    result['status'] = 'conflict' if result['conflicts'] else 'clear'
    result['reason'] = ('Overlapping reviewed intervals' if result['conflicts'] else
                        'No overlap in the complete user-confirmed busy schedule')
    result['trace'].append('Half-open overlap: event_start < busy_end and busy_start < event_end')
    return result
