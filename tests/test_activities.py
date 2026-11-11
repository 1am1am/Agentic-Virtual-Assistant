import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import activities

class FeedTests(unittest.TestCase):
    def test_ctsv_source_keeps_excerpt_link_and_mention_not_awarded_points(self):
        source=activities.SOURCES[0]
        raw=json.dumps({'data':[{'title':'Workshop xanh','slug':'workshop-xanh','content':'<p>Tham gia được ghi nhận điểm rèn luyện theo thông báo.</p>','createdAt':'2026-11-01T00:00:00Z'},{'title':'Thông báo kết quả học bổng','slug':'ket-qua','content':'không phải hoạt động mới'}]})
        items=activities.parse_source(source,raw)
        self.assertEqual(len(items),1);self.assertTrue(items[0]['mentions_drl']);self.assertNotIn('points_value',items[0]);self.assertEqual(items[0]['start'],None)
        self.assertEqual(items[0]['url'],'https://ctsv.hcmus.edu.vn/news/workshop-xanh')
        self.assertIn('Tham gia được ghi nhận',items[0]['text'])

    def test_explicit_calendar_time_is_distinct_from_publication_time(self):
        raw=json.dumps({'events':[{'title':'Hội thảo xanh','url':'https://hcmus.edu.vn/event/xanh','date_utc':'2026-11-01 01:00:00','utc_start_date':'2026-11-20 02:00:00','utc_end_date':'2026-11-20 04:00:00','description':'<p>Hội thảo sinh viên.</p>'}]})
        item=activities.parse_source(activities.SOURCES[2],raw)[0]
        self.assertNotEqual(item['start'],item['published_at']);self.assertTrue(item['start'].startswith('2026-11-20'))

    def test_refresh_retains_source_cache_on_failure_and_never_calls_ai(self):
        with tempfile.TemporaryDirectory() as folder:
            cache=Path(folder)/'activities.local.json';cache.write_text(json.dumps({'items':[{'id':'A','source_id':'ctsv','title':'Old','published_at':None}],'sources':[],'updated_at':None}))
            with patch.object(activities,'CACHE',cache),patch.object(activities,'_LAST_REFRESH',0),patch.object(activities.PublicPostReader,'get',side_effect=OSError('offline')):
                result=activities.refresh()
            self.assertEqual(result['items'][0]['id'],'A');self.assertEqual(result['sources'][0]['status'],'stale')

    def test_rss_refuses_external_article_links_and_entities(self):
        with self.assertRaises(ValueError):activities.parse_source(activities.SOURCES[1],'<!DOCTYPE rss><rss/>')
        with self.assertRaises(ValueError):activities.parse_source(activities.SOURCES[1],'<rss><channel><item><title>Workshop</title><link>https://evil.test/post</link></item></channel></rss>')

    def test_time_preview_uses_labeled_event_time_not_deadline_or_publication(self):
        body='Thời gian đăng ký: 01/11/2026\n- Thời gian tổ chức: 13g30 ngày 08/11/2026.\nĐịa điểm: Hội trường A'
        self.assertEqual(activities.source_time(body),'13g30 ngày 08/11/2026.')
        self.assertIsNone(activities.source_time('Đăng ngày 01/11/2026\nThời gian đăng ký: 02/11/2026'))
