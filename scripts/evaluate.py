"""Synthetic regression benchmark: not a claim of real-announcement accuracy."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assistant_core import extract_announcement, check_schedule


def cases():
    base = {'title': 'Ví dụ giả định', 'start': '2026-11-08T09:00:00+07:00',
            'end': '2026-11-08T11:00:00+07:00', 'location': None,
            'confirmed': True, 'time_confirmed': True}
    def busy(start, end):
        return {'id': 'B1', 'title': 'Lịch bận giả định', 'start': start, 'end': end, 'location': ''}
    return [
        ('complete_notice', 'extract', 'Tên hoạt động: Workshop AI\nThời gian: 07:30–11:00 ngày 08/11/2026\nĐịa điểm: Cơ sở NVC', {'title': 'Workshop AI', 'start': '2026-11-08T07:30:00+07:00', 'end': '2026-11-08T11:00:00+07:00', 'location': 'Cơ sở NVC'}),
        ('missing_year', 'extract', 'Thời gian: 07:30–11:00 ngày 08/11', {'start': None, 'end': None}),
        ('invalid_date', 'extract', 'Thời gian: 07:30–11:00 ngày 31/02/2026', {'start': None, 'end': None}),
        ('registration_not_event', 'extract', 'Hạn đăng ký: 08/11/2026 07:30', {'start': None, 'end': None}),
        ('checkin_not_event', 'extract', 'Thời gian: check-in 07:00 ngày 08/11/2026', {'start': None, 'end': None}),
        ('missing_end', 'extract', 'Bắt đầu: 08/11/2026 07:30', {'start': '2026-11-08T07:30:00+07:00', 'end': None}),
        ('explicit_duration', 'extract', 'Bắt đầu: 08/11/2026 07:30\nThời lượng: 2 giờ', {'end': '2026-11-08T09:30:00+07:00'}),
        ('two_starts_ambiguous', 'extract', 'Bắt đầu: 08/11/2026 07:30\nBắt đầu: 08/11/2026 08:30', {'start': None}),
        ('reversed_no_overnight_guess', 'extract', 'Thời gian: 23:00–01:00 ngày 08/11/2026', {'end': None}),
        ('empty_unreviewed', 'check', (base, [], False), {'status': 'insufficient'}),
        ('empty_reviewed', 'check', (base, [], True), {'status': 'clear'}),
        ('touching_endpoint', 'check', (base, [busy('2026-11-08T11:00:00+07:00', '2026-11-08T12:00:00+07:00')], True), {'status': 'clear'}),
        ('partial_overlap', 'check', (base, [busy('2026-11-08T10:00:00+07:00', '2026-11-08T12:00:00+07:00')], True), {'status': 'conflict'}),
        ('timezone_equivalence', 'check', (base, [busy('2026-11-08T03:00:00Z', '2026-11-08T05:00:00Z')], True), {'status': 'conflict'}),
        ('invalid_busy_abstain', 'check', (base, [busy('2026-11-08T10:00:00+07:00', None)], True), {'status': 'insufficient'}),
        ('unreviewed_event', 'check', ({**base, 'time_confirmed': False}, [], True), {'status': 'insufficient'}),
    ]


def run():
    outcomes = []
    for identifier, kind, value, expected in cases():
        start = time.perf_counter()
        actual = extract_announcement(value) if kind == 'extract' else check_schedule(*value)
        mismatch = {key: {'expected': val, 'actual': actual.get(key)} for key, val in expected.items() if actual.get(key) != val}
        outcomes.append({'id': identifier, 'kind': kind, 'passed': not mismatch,
                         'expected': expected, 'actual': {key: actual.get(key) for key in expected},
                         'latency_ms': round((time.perf_counter() - start) * 1000, 3), 'mismatch': mismatch})
    return {'dataset_kind': 'synthetic_regression_not_real_world_accuracy',
            'total': len(outcomes), 'passed': sum(o['passed'] for o in outcomes),
            'failed': [o['id'] for o in outcomes if not o['passed']], 'cases': outcomes}


if __name__ == '__main__':
    result = run()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(bool(result['failed']))
