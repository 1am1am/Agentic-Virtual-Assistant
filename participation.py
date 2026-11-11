"""Identify explicitly announced quizzes and surveys and retain their source labels."""
import re
import unicodedata

QUIZ = r'\b(?:trắc nghiệm|quiz|bài kiểm tra|bài test)\b'
SURVEY = r'\bkhảo sát\b'
TASK = r'\b(?:bài thu hoạch|bài đánh giá)\b'
FIXED_TEST = r'\b(?:ca thi|lịch thi|phòng thi|thi trực tiếp|thi tập trung|giờ thi|thời gian thi|thời gian tổ chức)\b'
ONLINE = r'\b(?:trực tuyến|online|tại nhà|moodle|tự chọn thời gian|bất cứ lúc nào)\b'
DEADLINE = re.compile(
    r'^\s*(?:(?:[-–•●]|\d+[.)])\s*)?'
    r'(?:hạn(?: chót| cuối| nộp(?: bài)?| hoàn thành| làm bài| thực hiện)?|'
    r'thời hạn(?: nộp(?: bài)?| hoàn thành| làm bài| thực hiện)?|'
    r'thời gian (?:thực hiện|hoàn thành|nộp bài|làm bài(?: và khảo sát)?))\s*[:：–-]\s*(.*)$',
    re.I,
)
DATE = re.compile(r'\b(?:\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?|\d{4}-\d{2}-\d{2}|ngày\s+\d{1,2}\s+tháng\s+\d{1,2})\b', re.I)
INLINE_DEADLINE = re.compile(r'\b(?:hoàn thành|nộp bài|làm bài)\s+(?:bài\s+)?(?:trước|chậm nhất)\s+(.+)', re.I)
CLOCK = re.compile(r'(?<!\d)\d{1,2}(?:[:hg]\s*\d{1,2}|\s*giờ\b)', re.I)


def _search(pattern, text):
    return re.search(pattern, text, re.I)


def quiz_or_survey(title, source):
    title = unicodedata.normalize('NFC', title or '')
    source = unicodedata.normalize('NFC', source or '')
    quiz_in_title = _search(QUIZ, title)
    survey_in_title = _search(SURVEY, title)
    task_in_title = _search(TASK, title)
    first_line = next((line for line in source.splitlines() if line.strip()), '')
    # A workshop's incidental feedback form must not change its main category.
    if not (quiz_in_title or survey_in_title or task_in_title or _search(QUIZ + '|' + SURVEY + '|' + TASK, first_line)):
        return None
    if quiz_in_title or _search(QUIZ, first_line) or (task_in_title and _search(QUIZ, source)):
        kind = 'quiz'
    elif survey_in_title or _search(SURVEY, first_line):
        kind = 'survey'
    else:
        kind = 'assignment'
    lines = [line.strip() for line in source.splitlines() if line.strip()]
    deadlines = []
    fixed_time = bool(_search(FIXED_TEST, source))
    for i, line in enumerate(lines):
        dates = DATE.findall(line)
        clocks = CLOCK.findall(line)
        if len(dates) == 1 and clocks and (
            _search(r'^(?:[-–•●]\s*|\d+[.)]\s*)?(?:thời gian|bắt đầu)\s*:', line)
            or (len(clocks) >= 2 and _search(r'\bthời gian làm bài\b', line))
        ):
            fixed_time = True
        match = DEADLINE.match(line) or INLINE_DEADLINE.search(line)
        if not match:
            continue
        value = match[1] or (lines[i + 1] if i + 1 < len(lines) else '')
        if DATE.search(value) and len(value) <= 240 and value not in deadlines:
            deadlines.append(value)
    deadline = deadlines[0] if len(deadlines) == 1 else None
    questions = _search(r'(?<!\d)([1-9]\d{0,3})\s+câu(?: hỏi)?\s+trắc nghiệm\b', source)
    duration = _search(r'\b(?:thời gian|thời lượng) làm bài\s*[:：]?\s*([1-9]\d{0,2})\s*phút\b', source)
    return {
        'kind': kind,
        'self_paced': bool((_search(ONLINE, source) or deadlines) and not fixed_time),
        'deadline': deadline,
        'questions': int(questions[1]) if questions else None,
        'duration_minutes': int(duration[1]) if duration else None,
    }
