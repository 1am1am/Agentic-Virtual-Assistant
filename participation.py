"""Identify assessments and preserve published participation windows and links."""
import re
import unicodedata

from source_reader import source_url_or_none

QUIZ = r'\b(?:trắc nghiệm|quiz|bài kiểm tra|bài test)\b'
SURVEY = r'\bkhảo sát\b'
TASK = r'\b(?:bài thu hoạch|bài đánh giá)\b'
CONTEST = r'\b(?:cuộc thi|hội thi)\b'
FIXED_TEST = r'\b(?:ca thi|lịch thi|phòng thi|thi trực tiếp|thi tập trung)\b'
ONLINE = r'\b(?:trực tuyến|online|tại nhà|moodle|tự chọn thời gian|bất cứ lúc nào)\b'
LINE_PREFIX = r'^\W*(?:\d+[.)]\s*)?'
DEADLINE = re.compile(
    LINE_PREFIX +
    r'(?:hạn(?: chót| cuối| nộp(?: bài)?| hoàn thành| làm bài| thực hiện)?|'
    r'thời hạn(?: nộp(?: bài)?| hoàn thành| làm bài| thực hiện)?|'
    r'thời gian (?:thực hiện|hoàn thành|nộp bài|làm bài(?: và khảo sát)?))\s*[:：–-]\s*(.*)$',
    re.I,
)
CONTEST_TIME = re.compile(
    LINE_PREFIX + r'(?:thời gian (?:dự thi|tham gia dự thi|thi|diễn ra cuộc thi)|khung giờ dự thi)\s*[:：–-]\s*(.*)$',
    re.I,
)
EVENT_TIME = re.compile(
    LINE_PREFIX + r'(?:thời gian(?: tổ chức)?|bắt đầu|giờ thi)\s*[:：–-]\s*(.*)$', re.I,
)
ACTION_LINK = re.compile(
    LINE_PREFIX + r'(?:link|đường dẫn) (?:tham gia dự thi|dự thi|làm bài|trả lời khảo sát|khảo sát)\s*[:：–-]\s*(.*)$',
    re.I,
)
DATE = re.compile(r'\b(?:\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?|\d{4}-\d{2}-\d{2}|ngày\s+\d{1,2}\s+tháng\s+\d{1,2})\b', re.I)
INLINE_DEADLINE = re.compile(r'\b(?:hoàn thành|nộp bài|làm bài)\s+(?:bài\s+)?(?:trước|chậm nhất)\s+(.+)', re.I)
CLOCK = re.compile(r'(?<!\d)\d{1,2}(?:[:hg]\s*\d{1,2}|\s*giờ\b)', re.I)
WINDOW_END = re.compile(r'\b(?:đến hết|tới hết|đến ngày|tới ngày)\b', re.I)
URL = re.compile(r'https?://[^\s<>"\']+', re.I)


def _search(pattern, text):
    return re.search(pattern, text, re.I)


def _label_value(match, lines, index):
    return match[1].strip() or (lines[index + 1] if index + 1 < len(lines) else '')


def quiz_or_survey(title, source):
    title = unicodedata.normalize('NFC', title or '')
    source = unicodedata.normalize('NFC', source or '')
    quiz_in_title = _search(QUIZ, title)
    survey_in_title = _search(SURVEY, title)
    task_in_title = _search(TASK, title)
    first_line = next((line for line in source.splitlines() if line.strip()), '')
    heading = title + '\n' + first_line
    online_contest = _search(CONTEST, heading) and (
        _search(ONLINE, heading) or _search(r'\bhình thức(?: dự thi| thi)?\s*[:：–-]\s*(?:trực tuyến|online)\b', source)
    )
    # A workshop's incidental feedback form must not change its main category.
    if not (online_contest or quiz_in_title or survey_in_title or task_in_title or _search(QUIZ + '|' + SURVEY + '|' + TASK, first_line)):
        return None
    if quiz_in_title or _search(QUIZ, first_line) or ((task_in_title or online_contest) and _search(QUIZ, source)):
        kind = 'quiz'
    elif survey_in_title or _search(SURVEY, first_line):
        kind = 'survey'
    elif online_contest:
        kind = 'contest'
    else:
        kind = 'assignment'
    lines = [line.strip() for line in source.splitlines() if line.strip()]
    deadlines = []
    action_links = set()
    fixed_time = bool(_search(FIXED_TEST, source))
    for i, line in enumerate(lines):
        action = ACTION_LINK.match(line)
        if action:
            for match in URL.finditer(_label_value(action, lines, i)):
                url = match[0].rstrip('.,;!?)]')
                try:
                    if url.startswith('https://') and source_url_or_none(url):
                        action_links.add(url)
                except ValueError:
                    continue
        schedule = CONTEST_TIME.match(line) or EVENT_TIME.match(line)
        if schedule:
            value = _label_value(schedule, lines, i)
            dates = DATE.findall(value)
            if len(dates) == 1 and CLOCK.search(value) and not WINDOW_END.search(value):
                fixed_time = True
            if (online_contest or CONTEST_TIME.match(line)) and (len(dates) >= 2 or (dates and WINDOW_END.search(value))):
                if len(value) <= 240 and value not in deadlines:
                    deadlines.append(value)
        match = DEADLINE.match(line) or INLINE_DEADLINE.search(line)
        if not match:
            continue
        value = _label_value(match, lines, i)
        if len(DATE.findall(value)) == 1 and len(CLOCK.findall(value)) >= 2 and _search(r'\bthời gian làm bài\b', line) and not WINDOW_END.search(value):
            fixed_time = True
        if DATE.search(value) and len(value) <= 240 and value not in deadlines:
            deadlines.append(value)
    deadline = deadlines[0] if len(deadlines) == 1 else None
    questions = _search(r'(?<!\d)([1-9]\d{0,3})\s+câu(?: hỏi)?\s+trắc nghiệm\b', source)
    duration = _search(r'\b(?:thời gian|thời lượng) làm bài\s*[:：]?\s*([1-9]\d{0,2})\s*phút\b', source)
    result = {
        'kind': kind,
        'self_paced': not fixed_time and bool(deadlines or (not online_contest and _search(ONLINE, source))),
        'deadline': deadline,
        'questions': int(questions[1]) if questions else None,
        'duration_minutes': int(duration[1]) if duration else None,
    }
    if len(action_links) == 1:
        result['action_url'] = next(iter(action_links))
    return result
