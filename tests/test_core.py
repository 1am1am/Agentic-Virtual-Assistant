"""Behavioral tests for conservative local extraction and interval checks."""
import importlib
import unittest


class ScheduleTests(unittest.TestCase):
    def event(self, **changes):
        event = dict(title='AI', start='2026-11-08T09:00:00+07:00',
                     end='2026-11-08T11:00:00+07:00', location=None,
                     confirmed=True, time_confirmed=True)
        event.update(changes)
        return event

    def test_half_open_overlap_with_timezone_conversion(self):
        core = importlib.import_module('assistant_core')
        busy = [dict(id='b', title='Class', start='2026-11-08T03:00:00Z',
                     end='2026-11-08T05:00:00Z', location='NVC')]
        r = core.check_schedule(self.event(), busy, True)
        self.assertEqual(r['status'], 'conflict')
        self.assertEqual(r['conflicts'], [dict(id='b', title='Class',
            start=busy[0]['start'], end=busy[0]['end'],
            overlap_start='2026-11-08T10:00:00+07:00', overlap_end='2026-11-08T11:00:00+07:00')])
        for intervals in ([], [dict(id='a', title='Adjacent', start='2026-11-08T11:00:00+07:00',
                                   end='2026-11-08T12:00:00+07:00')]):
            self.assertEqual(core.check_schedule(self.event(), intervals, True)['status'], 'clear')

    def test_invalid_busy_interval_prevents_any_conclusion(self):
        core = importlib.import_module('assistant_core')
        for start, end in [(None, None), ('2026-11-08T09:00:00', '2026-11-08T10:00:00'),
                           ('2026-11-08T09:00:00+07:99', '2026-11-08T10:00:00+07:00'),
                           ('2026-11-08T09:00:00+07:00', '2026-11-08T08:00:00+07:00')]:
            with self.subTest(start=start, end=end):
                r = core.check_schedule(self.event(), [dict(id='bad', start=start, end=end)], True)
                self.assertEqual(r['status'], 'insufficient')
                self.assertEqual(r['conflicts'], [])
                self.assertIn('busy', r['reason'].lower())

    def test_schedule_schema_validation(self):
        core = importlib.import_module('assistant_core')
        cases = [(None, [], True), ([], [], True), (self.event(), {}, True),
                 (self.event(), [None], True), (self.event(), [], 'true'),
                 (self.event(confirmed=1), [], True), (self.event(time_confirmed='yes'), [], True),
                 (self.event(title='a'*301), [], True), (self.event(start=[]), [], True),
                 (self.event(), [dict(id=3)], True), (self.event(), [{}]*301, True)]
        for event, busy, confirmed in cases:
            with self.subTest(event=event, busy_type=type(busy), confirmed=confirmed):
                with self.assertRaises(ValueError):
                    core.check_schedule(event, busy, confirmed)

    def test_unreviewed_or_incomplete_inputs_are_insufficient(self):
        core = importlib.import_module('assistant_core')
        self.assertTrue(hasattr(core, 'check_schedule'), 'schedule checker needed')
        cases = [(self.event(confirmed=False), [], True),
                 (self.event(time_confirmed=False), [], True),
                 (self.event(), [], False), (self.event(start=None), [], True),
                 (self.event(end=None), [], True),
                 (self.event(start='2026-11-08T09:00:00'), [], True),
                 (self.event(end='2026-11-08T08:00:00+07:00'), [], True)]
        for event, busy, confirmed in cases:
            with self.subTest(event=event, confirmed=confirmed):
                r = core.check_schedule(event, busy, confirmed)
                self.assertEqual(r['status'], 'insufficient')
                self.assertTrue(r['reason'])
                self.assertEqual(r['conflicts'], [])
                self.assertTrue(r['trace'])


class ExtractionTests(unittest.TestCase):
    def test_labeled_title_location_preserve_evidence(self):
        for text in ('Tên hoạt động: Workshop AI\nĐịa điểm: Cơ sở Nguyễn Văn Cừ',
                     'Title: Workshop AI\nLocation: Cơ sở Nguyễn Văn Cừ'):
            with self.subTest(text=text):
                r = importlib.import_module('assistant_core').extract_announcement(text, 'https://example.org/post')
                self.assertEqual(r['title'], 'Workshop AI')
                self.assertEqual(r['location'], 'Cơ sở Nguyễn Văn Cừ')
                self.assertIn(r['evidence']['title'], text)
                self.assertIn(r['evidence']['location'], text)
                self.assertEqual(r['source_url'], 'https://example.org/post')

    def test_labeled_datetime_formats(self):
        cases = [
            'Thời gian: 07:30 - 11:00 ngày 08/11/2026',
            'Thời gian: 08/11/2026 07:30–11:00',
            'Bắt đầu: 08/11/2026 07:30\nKết thúc: 08/11/2026 11:00',
            'Start: 2026-11-08 07:30\nEnd: 2026-11-08 11:00',
            'Time: 07h30 - 11h00 ngày 08/11/2026',
        ]
        for text in cases:
            with self.subTest(text=text):
                r = importlib.import_module('assistant_core').extract_announcement(text)
                self.assertEqual(r['start'], '2026-11-08T07:30:00+07:00')
                self.assertEqual(r['end'], '2026-11-08T11:00:00+07:00')
                self.assertTrue(r['evidence']['start'])
                self.assertTrue(r['evidence']['end'])

    def test_ambiguities_never_choose_a_candidate(self):
        cases = [
            ('Title: A\nTitle: B', ('title',)),
            ('Location: A\nLocation: B', ('location',)),
            ('Start: 08/11/2026 07:30\nStart: 08/11/2026 08:30', ('start',)),
            ('Time: 07:30 - 11:00 ngày 08/11/2026 và 09/11/2026', ('start', 'end')),
            ('Time: 07:30 - 08:00 - 11:00 ngày 08/11/2026', ('start', 'end')),
            ('Time: 07:30 ngày 08/11/2026 (check-in)', ('start',)),
            ('Thời gian: đăng ký 08/11/2026 07:30', ('start',)),
            ('Start: 08/11/2026 07:30\nEnd: 08/11/2026 06:30', ('end',)),
            ('Time: 31/02/2026 07:30-11:00', ('start', 'end')),
            ('Time: 08/11 07:30-11:00', ('start', 'end')),
        ]
        for text, fields in cases:
            with self.subTest(text=text):
                r = importlib.import_module('assistant_core').extract_announcement(text)
                for field in fields:
                    self.assertIsNone(r[field])
                self.assertTrue(r['warnings'])

    def test_explicit_duration_derives_end_with_evidence(self):
        for duration in ('Thời lượng: 2 giờ 30 phút', 'Duration: 150 minutes'):
            r = importlib.import_module('assistant_core').extract_announcement('Start: 08/11/2026 23:00\n' + duration)
            self.assertEqual(r['end'], '2026-11-09T01:30:00+07:00')
            self.assertIn(duration, r['evidence']['end'])
            self.assertIn('Start: 08/11/2026 23:00', r['evidence']['end'])

    def test_extraction_payload_validation(self):
        core = importlib.import_module('assistant_core')
        for text, url in [(None, ''), ([], ''), ('x' * 20001, ''), ('ok', None),
                          ('ok', 'javascript:alert(1)'), ('ok', 'https://'),
                          ('ok', 'https://a b/'), ('ok', 'http://u:p@host/'),
                          ('Title: ' + 'a' * 301, '')]:
            with self.subTest(text_type=type(text), url=url):
                with self.assertRaises(ValueError):
                    core.extract_announcement(text, url)

    def test_empty_extraction_contract(self):
        self.assertIsNotNone(importlib.util.find_spec('assistant_core'), 'core module needed')
        result = importlib.import_module('assistant_core').extract_announcement('', '')
        self.assertEqual({k: result[k] for k in ('title', 'start', 'end', 'location')},
                         dict.fromkeys(('title', 'start', 'end', 'location')))
        self.assertEqual(result['source_url'], '')
        self.assertEqual(result['engine'], 'rules')
        self.assertIs(result['requires_review'], True)
        self.assertEqual(result['evidence'], {})
        self.assertEqual(len(result['warnings']), 4)
        self.assertTrue(result['trace'])
