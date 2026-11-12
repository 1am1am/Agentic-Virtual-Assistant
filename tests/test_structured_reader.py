"""Đọc dòng lịch có nhãn: không cần AI, vẫn đi qua bộ kiểm chứng trích dẫn."""
import threading
import time
import unicodedata
import unittest
from unittest.mock import patch

import agent_v2 as agent
import import_cache
from structured_reader import structured_proposal, is_source_schedule

FEED = ('Hội thảo Khoa học Sinh viên 2026\n\nMô tả hoạt động.\n\n'
        'Dữ liệu lịch sự kiện do nguồn công bố:\nBắt đầu: 2026-11-12 08:00:00\nKết thúc: 2026-11-13 17:00:00\n'
        'Múi giờ: UTC+7\nĐịa điểm: 227 Nguyễn Văn Cừ, Phường Chợ Quán, TP.HCM')
LABELED = ('Ngày hội Tình nguyện\nThời gian: 08:30–11:00 ngày 20/11/2026\nĐịa điểm: Sân trường cơ sở Linh Trung\n'
           'Sinh viên tham gia được cộng 5 điểm rèn luyện.')


class StructuredProposalTests(unittest.TestCase):
    def test_feed_block_is_read_without_ai(self):
        with patch.object(agent, 'propose') as propose:
            result = agent.import_activity('TEXT', FEED)
        propose.assert_not_called()
        self.assertEqual((result['status'], result['reader']), ('READY', 'structured'))
        a = result['activity']
        self.assertEqual(len(a), 11)
        self.assertEqual((a['title'], a['start_time'], a['end_time'], a['location']),
                         ('Hội thảo Khoa học Sinh viên 2026', '2026-11-12T08:00', '2026-11-13T17:00',
                          '227 Nguyễn Văn Cừ, Phường Chợ Quán, TP.HCM'))
        self.assertFalse([f for f in a['data_flags'] if f['field'] in ('title', 'start_time', 'end_time', 'location')])

    def test_block_without_title_still_reads_time_and_flags_title(self):
        raw = FEED[FEED.index('Dữ liệu'):]
        with patch.object(agent, 'propose') as propose:
            a = agent.import_activity('TEXT', '\n\n' + raw)['activity']
        propose.assert_not_called()
        self.assertIsNone(a['title'])
        self.assertEqual(a['start_time'], '2026-11-12T08:00')
        self.assertTrue(any(f['field'] == 'title' for f in a['data_flags']))

    def test_unknown_values_fall_back_to_ai(self):
        raw = FEED.replace('Bắt đầu: 2026-11-12 08:00:00', 'Bắt đầu: Chưa rõ')
        self.assertTrue(is_source_schedule(raw))
        self.assertIsNone(structured_proposal(raw))
        with patch.object(agent, 'propose', side_effect=agent.ExtractionError('offline')) as propose:
            result = agent.import_activity('TEXT', raw)
        propose.assert_called_once()
        self.assertEqual(result['status'], 'EXTRACTION_FAILED')

    def test_foreign_timezone_is_not_converted(self):
        self.assertIsNone(structured_proposal(FEED.replace('UTC+7', 'UTC+0')))

    def test_single_line_range_location_and_explicit_points(self):
        p = structured_proposal(LABELED)
        a = agent.activity_from_proposal(LABELED, None, p)
        self.assertEqual((a['start_time'], a['end_time'], a['location'], a['points_value']),
                         ('2026-11-20T08:30', '2026-11-20T11:00', 'Sân trường cơ sở Linh Trung', 5))

    def test_registration_deadline_is_not_an_event_time(self):
        raw = 'Cuộc thi Ý tưởng\nThời gian bắt đầu: 01/12/2026 08:00\nKết thúc: hạn chót đăng ký 30/11/2026 17:00'
        self.assertIsNone(structured_proposal(raw))

    def test_pending_venue_is_unknown(self):
        p = structured_proposal(LABELED.replace('Sân trường cơ sở Linh Trung', 'sẽ thông báo sau'))
        self.assertFalse([c for c in p['sessions'][0]['candidates'] if c['field'] == 'location'])

    def test_quotes_are_verified_against_decomposed_vietnamese(self):
        raw = unicodedata.normalize('NFD', FEED)
        a = agent.activity_from_proposal(raw, None, structured_proposal(raw))
        self.assertEqual(a['start_time'], '2026-11-12T08:00')
        self.assertEqual(a['source_text'], raw)

    def test_fabricated_proposal_value_is_still_rejected(self):
        p = structured_proposal(LABELED)
        p['sessions'][0]['candidates'][0]['value'] = '2026-11-21T08:30'
        self.assertIsNone(agent.activity_from_proposal(LABELED, None, p)['start_time'])


class FallbackWhenAIFailsTests(unittest.TestCase):
    def test_ai_failure_with_labeled_schedule_returns_reviewable_draft(self):
        with patch.object(agent, 'propose', side_effect=agent.ExtractionError('Lượt đọc tạm thời đã hết.')):
            result = agent.import_activity('TEXT', LABELED)
        self.assertEqual((result['status'], result['reader']), ('READY', 'structured_fallback'))
        self.assertIn('AI chưa phản hồi', result['message'])
        self.assertEqual(result['activity']['review_status'], 'DRAFT')
        self.assertEqual(result['activity']['start_time'], '2026-11-20T08:30')

    def test_ai_failure_without_labels_still_fails_honestly(self):
        raw = 'Workshop AI diễn ra 08:30–11:00 ngày 20/11/2026 tại Hội trường I.'
        with patch.object(agent, 'propose', side_effect=agent.ExtractionError('offline')):
            result = agent.import_activity('TEXT', raw)
        self.assertEqual(result['status'], 'EXTRACTION_FAILED')
        self.assertIsNone(result['activity'])

    def test_fallback_drafts_are_not_cached(self):
        import_cache._CACHE.clear()
        with patch.object(agent, 'propose', side_effect=agent.ExtractionError('offline')):
            first = import_cache.import_cached('TEXT', LABELED)
        self.assertEqual(first['reader'], 'structured_fallback')
        self.assertFalse(import_cache._CACHE)

    def test_url_mode_uses_the_same_fallback(self):
        snapshot = {'text': LABELED, 'input_url': 'https://ctsv.hcmus.edu.vn/news/a', 'resolved_url': 'https://ctsv.hcmus.edu.vn/news/a',
                    'fetched_at': '2026-11-12T08:00'}
        with patch('source_reader.acquire_post', return_value=snapshot), \
                patch.object(agent, 'propose', side_effect=agent.ExtractionError('offline')):
            result = agent.import_activity('URL', 'https://ctsv.hcmus.edu.vn/news/a')
        self.assertEqual(result['status'], 'READY')
        self.assertEqual(result['activity']['source_url'], 'https://ctsv.hcmus.edu.vn/news/a')

    def test_busy_inference_slot_is_waited_for_not_failed(self):
        slot = agent.ai_provider._INFERENCE_SLOT
        self.assertTrue(slot.acquire(blocking=False))
        threading.Timer(0.2, slot.release).start()
        good = {'message': {'content': '{"title_candidates":[],"sessions":[],"explicit_numbers":[],"revisions":[],"issues":[]}'}}
        started = time.monotonic()
        with patch.object(agent.ai_provider, 'active_provider', return_value='ollama'), \
                patch.object(agent.ai_provider, '_request', return_value=good):
            self.assertEqual(agent.propose('Xin chào')['sessions'], [])
        self.assertGreaterEqual(time.monotonic() - started, 0.15)

    def test_slot_wait_has_a_limit(self):
        slot = agent.ai_provider._INFERENCE_SLOT
        self.assertTrue(slot.acquire(blocking=False))
        try:
            with patch.object(agent, 'SLOT_WAIT', 0.05), self.assertRaisesRegex(agent.ExtractionError, 'thông báo khác'):
                agent.propose('Xin chào')
        finally:
            slot.release()


if __name__ == '__main__':
    unittest.main()
