import copy
import json
import unittest
from unittest.mock import patch

import antigravity_reader as reader
import gemini_provider
from participation import quiz_or_survey
from source_reader import FetchError, facebook_post_text, hcmus_calendar_entry

URL = 'https://example.com/bai-trac-nghiem'
SOURCE = 'Bài trắc nghiệm trực tuyến\nHạn hoàn thành: 20/11/2026.\n10 câu trắc nghiệm, thời gian làm bài 15 phút.'


def interaction():
    return {'status': 'completed', 'steps': [
        {'type': 'url_context_call', 'id': 'call', 'arguments': {'urls': [URL]}},
        {'type': 'url_context_result', 'call_id': 'call', 'result': [{'url': URL, 'status': 'success'}]},
        {'type': 'model_output', 'content': [{'type': 'text', 'text': f'BEGIN_POST\n{SOURCE}\nEND_POST'}]},
    ]}


class PublicLinkTests(unittest.TestCase):
    def test_facebook_requires_the_exact_post_and_a_complete_caption(self):
        url = 'https://web.facebook.com/osa.hcmus/posts/pfbidExample'
        identity = {'id': 'story-id', 'post_id': '1234'}
        def node(caption):
            content = {**identity, 'message': {'text': caption}}
            return {'node_v2': {**identity, '__typename': 'Story', 'permalink_url': url,
                                'comet_sections': {'content': {'story': content}}}}
        def page(*data):
            return '<meta property="og:description" content="Teaser">' + ''.join(
                '<script type="application/json">' + json.dumps(item) + '</script>' for item in data)
        self.assertEqual(facebook_post_text(page(node(SOURCE)), url.replace('web.facebook', 'www.facebook') + '/?mibextid=example'), SOURCE)
        self.assertEqual(facebook_post_text(page(node(SOURCE)), 'https://web.facebook.com/osa.hcmus/posts/bai-goc/1234/'), SOURCE)
        self.assertIsNone(facebook_post_text(page(node(SOURCE)), url + 'Other'))
        self.assertIsNone(facebook_post_text(page(node(SOURCE)), url, input_url=url + 'Other'))
        self.assertIsNone(facebook_post_text(page(node(SOURCE + '…')), url))
        self.assertIsNone(facebook_post_text(page(node(SOURCE), node(SOURCE + ' Bản khác.')), url))
        self.assertIsNone(facebook_post_text(page(), url))

    def test_hcmus_event_metadata_belongs_to_the_exact_official_event(self):
        url = 'https://hcmus.edu.vn/event/hoi-thao/'
        event = {'@type': 'Event', 'url': url, 'name': 'Hội thảo',
                 'startDate': '2026-11-20T09:00:00+07:00', 'endDate': '2026-11-20T10:00:00+07:00'}
        def html(value):
            return '<script type="application/ld+json">' + json.dumps([value]) + '</script>'
        self.assertIn('Bắt đầu: 2026-11-20T09:00:00+07:00', hcmus_calendar_entry(html(event), url))
        self.assertIsNone(hcmus_calendar_entry(html(event), url.replace('hoi-thao', 'khac')))
        self.assertIsNone(hcmus_calendar_entry(html({**event, 'eventStatus': 'https://schema.org/EventCancelled'}), url))

    def test_link_preview_requires_exact_successful_call_and_matching_post(self):
        self.assertEqual(reader._transcript(interaction(), URL), SOURCE)
        for change in ('foreign-url', 'failed', 'truncated', 'repeated', 'unbound'):
            result = copy.deepcopy(interaction())
            if change == 'foreign-url':
                result['steps'][1]['result'][0]['url'] += '-other'
            elif change == 'failed':
                result['steps'][1]['result'][0]['status'] = 'paywall'
            elif change == 'truncated':
                result['steps'][2]['content'][0]['text'] = 'BEGIN_POST\n' + SOURCE
            elif change == 'repeated':
                result['steps'].append(result['steps'][0])
            else:
                result['steps'][1]['call_id'] = 'other'
            with self.subTest(change=change), self.assertRaises(FetchError):
                reader._transcript(result, URL)

    def test_preview_only_passes_public_url_and_reuses_result(self):
        with patch.object(reader, '_CACHE', reader.OrderedDict()), patch.object(reader, '_public_post_url', return_value=URL), \
                patch.object(gemini_provider, 'configuration', return_value=('fake-key', 'gemini-test')), \
                patch.object(gemini_provider, 'request_agent', return_value=interaction()) as remote:
            self.assertEqual(reader.read_preview(URL), {'url': URL, 'text': SOURCE})
            self.assertEqual(reader.read_preview(URL)['text'], SOURCE)
            self.assertEqual(remote.call_count, 1)
            payload = remote.call_args.args[0]
            self.assertEqual(payload['tools'], [{'type': 'url_context'}])
            self.assertEqual(payload['environment']['network'], 'disabled')
            self.assertNotIn('fake-key', str(payload))

    def test_private_access_tokens_are_not_sent_to_agent(self):
        private = URL + '?access_token=abc'
        with patch.object(reader, 'public_target', return_value=(reader.urlsplit(private), 'example.com', 443, '1.1.1.1')), \
                patch.object(gemini_provider, 'request_agent') as remote:
            with self.assertRaises(FetchError):
                reader.read_preview(private)
            remote.assert_not_called()


class ParticipationTests(unittest.TestCase):
    def test_online_contest_preserves_emoji_label_window_and_azota_link(self):
        title = 'CUỘC THI TRỰC TUYẾN TÌM HIỂU PHÁP LUẬT NĂM 2026'
        window = 'Từ 09 giờ 00 ngày 09/11/2026 đến hết ngày 13/11/2026.'
        post = f'{title}\n📅THỜI GIAN DỰ THI:\n{window}\n🔗LINK THAM GIA DỰ THI:\nhttps://azota.vn/de-thi/example'
        self.assertEqual(quiz_or_survey(title, post), {
            'kind': 'contest', 'self_paced': True, 'deadline': window, 'questions': None,
            'duration_minutes': None, 'action_url': 'https://azota.vn/de-thi/example',
        })
        single_session = post.replace(window, '09 giờ 00 ngày 09/11/2026.')
        self.assertFalse(quiz_or_survey(title, single_session)['self_paced'])

    def test_quiz_keeps_deadline_duration_and_question_count_separate(self):
        self.assertEqual(quiz_or_survey(None, SOURCE), {
            'kind': 'quiz', 'self_paced': True, 'deadline': '20/11/2026.', 'questions': 10, 'duration_minutes': 15,
        })

    def test_feedback_form_does_not_turn_workshop_into_survey(self):
        self.assertIsNone(quiz_or_survey('Workshop khoa học', 'Workshop khoa học\nSau chương trình, làm khảo sát trực tuyến.'))

    def test_fixed_exam_and_conflicting_deadlines_are_not_collapsed(self):
        fixed = quiz_or_survey('Bài kiểm tra', 'Thi trực tiếp tại phòng thi A.\nHạn nộp: 20/11/2026')
        self.assertFalse(fixed['self_paced'])
        online = quiz_or_survey('Bài kiểm tra online', 'Thời gian: 8h00 ngày 20/11/2026.')
        self.assertFalse(online['self_paced'])
        multiple = quiz_or_survey('Khảo sát', 'Làm trực tuyến.\nHạn hoàn thành: 20/11/2026\nHạn hoàn thành: 21/11/2026')
        self.assertIsNone(multiple['deadline'])
