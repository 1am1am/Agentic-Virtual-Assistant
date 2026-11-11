"""Frame 5 contracts and failure paths. Fixtures simulate proposals, not accuracy."""
from copy import deepcopy
import json
import socket
import unittest
from unittest.mock import patch

import agent_v2 as agent
from source_reader import public_target, acquire_post, FetchError, ArticleText
from campus_schedule import check_schedule_conflict, compare_reviewed

RAW = 'Workshop AI diễn ra 08:30–11:00 ngày 20/11/2026 tại Hội trường I.'


def evidence(quote=RAW, occurrence=1):
    return [{'quote':quote,'occurrence':occurrence}]


def candidate(field, value, role, session=None, components=None, quote=RAW):
    return {'field':field,'value':value,'session_id':session,'role':role,'evidence':evidence(quote),'components':components}


def clock(hour, minute=0, year=2026, month=11, day=20, period=None):
    return dict(year=year,month=month,day=day,hour=hour,minute=minute,period=period,
                evidence_refs={key:0 if key!='period' or period else None for key in agent.COMPONENT_KEYS})


def fixture(raw=RAW):
    return {'title_candidates':[candidate('title','Workshop AI','TITLE',quote=raw)],
      'sessions':[{'session_id':'S1','kind':'FIXED','evidence':evidence(raw),'candidates':[
        candidate('start_time','2026-11-20T08:30','EVENT_START','S1',clock(8,30),raw),
        candidate('end_time','2026-11-20T11:00','EVENT_END','S1',clock(11),raw),
        candidate('location','Hội trường I','LOCATION','S1',quote=raw)]}],
      'explicit_numbers':[],'revisions':[],'issues':[]}


class AgentContractTests(unittest.TestCase):
    def test_exact_draft_fields_raw_preservation_and_stable_id(self):
        a=agent.activity_from_proposal(RAW,None,fixture())
        self.assertEqual(len(a),11);self.assertEqual(a['review_status'],'DRAFT')
        self.assertEqual(a['start_time'],'2026-11-20T08:30')
        self.assertEqual(a['end_time'],'2026-11-20T11:00')
        self.assertEqual(a['source_text'],RAW)
        self.assertEqual(a['activity_id'],agent.activity_from_proposal(RAW,None,fixture())['activity_id'])
        self.assertNotEqual(a['activity_id'],agent.activity_from_proposal(RAW,'https://example.com/post',fixture())['activity_id'])

    def test_empty_text_uses_no_agent_and_has_missing_flags(self):
        with patch.object(agent,'propose') as propose:
            a=agent.parse_activity('  \n')
        propose.assert_not_called();self.assertEqual(a['source_text'],'  \n')
        self.assertIsNone(a['start_time']);self.assertTrue(a['data_flags'])

    def test_call_types_limits_and_import_statuses(self):
        with self.assertRaises(TypeError):agent.parse_activity(1)
        with self.assertRaises(ValueError):agent.parse_activity('x'*100001)
        self.assertEqual(agent.import_activity('UNKNOWN','x')['status'],'INPUT_ERROR')
        with patch.object(agent,'propose',side_effect=agent.ExtractionError('offline')):
            result=agent.import_activity('TEXT',RAW)
        self.assertEqual(result['status'],'EXTRACTION_FAILED');self.assertIsNone(result['activity'])

    def test_unsupported_candidate_is_not_hidden_by_supported_candidate(self):
        p=fixture();p['title_candidates'].append(candidate('title','Invented title','TITLE'))
        a=agent.activity_from_proposal(RAW,None,p)
        self.assertIsNone(a['title']);self.assertTrue(any('UNVERIFIED_EVIDENCE' in f['detail'] for f in a['data_flags']))

    def test_quote_occurrence_is_computed_from_raw(self):
        p=fixture();p['title_candidates'][0]['evidence'][0]['occurrence']=2
        a=agent.activity_from_proposal(RAW,None,p);self.assertIsNone(a['title'])
        raw=RAW+'\n'+RAW
        p['sessions']=[]
        self.assertEqual(agent.activity_from_proposal(raw,None,p)['title'],'Workshop AI')

    def test_fabricated_year_or_invalid_gregorian_date_is_withheld(self):
        for year,month,day in [(2027,11,20),(2026,2,30)]:
            p=fixture();c=p['sessions'][0]['candidates'][0]
            c['components'].update(year=year,month=month,day=day)
            c['value']=f'{year:04}-{month:02}-{day:02}T08:30'
            self.assertIsNone(agent.activity_from_proposal(RAW,None,p)['start_time'])

    def test_source_am_pm_conversion_and_hour_only(self):
        raw='Workshop AI diễn ra 2h chiều ngày 20/11/2026 tại Hội trường I.'
        p=fixture(raw);s=p['sessions'][0];s['candidates']=s['candidates'][:1]
        c=s['candidates'][0];c.update(value='2026-11-20T14:00',components=clock(2,period='chiều'))
        a=agent.activity_from_proposal(raw,None,p)
        self.assertEqual(a['start_time'],'2026-11-20T14:00');self.assertIsNone(a['end_time'])

    def test_deadline_and_check_in_never_substitute_for_event_times(self):
        for raw in ['Hạn đăng ký 08:30 ngày 20/11/2026','Check-in 08:30 ngày 20/11/2026']:
            p=fixture(raw);p['sessions'][0]['candidates']=p['sessions'][0]['candidates'][:1]
            a=agent.activity_from_proposal(raw,None,p);self.assertIsNone(a['start_time'])
        p=fixture();p['sessions'][0]['candidates'][0]['role']='REGISTRATION'
        self.assertIsNone(agent.activity_from_proposal(RAW,None,p)['start_time'])

    def test_multiple_sessions_are_not_one_long_interval(self):
        p=fixture();second=deepcopy(p['sessions'][0]);second['session_id']='S2'
        for c in second['candidates']:c['session_id']='S2'
        second['candidates']=second['candidates'][:1]
        p['sessions'].append(second)
        a=agent.activity_from_proposal(RAW,None,p)
        for field in ('start_time','end_time','location'):self.assertIsNone(a[field])
        self.assertTrue(any('MULTIPLE_SESSIONS' in f['detail'] for f in a['data_flags']))

    def test_same_session_duplicates_are_deduplicated(self):
        p=fixture();second=deepcopy(p['sessions'][0]);second['session_id']='S2'
        for c in second['candidates']:c['session_id']='S2'
        p['sessions'].append(second)
        self.assertEqual(agent.activity_from_proposal(RAW,None,p)['start_time'],'2026-11-20T08:30')

    def test_window_does_not_supply_fixed_event_times(self):
        p=fixture();p['sessions'][0]['kind']='WINDOW'
        a=agent.activity_from_proposal(RAW,None,p)
        self.assertIsNone(a['start_time']);self.assertEqual(a['location'],'Hội trường I')

    def test_revisions_require_review_instead_of_picking_latest(self):
        raw=RAW+'\nThông báo đổi lịch, sẽ xác nhận sau.';p=fixture()
        p['revisions']=[{'affected_fields':['start_time','end_time'],'evidence':evidence('Thông báo đổi lịch, sẽ xác nhận sau.')}]
        a=agent.activity_from_proposal(raw,None,p)
        self.assertIsNone(a['start_time']);self.assertIsNone(a['end_time'])
        self.assertTrue(any('REVISION_REQUIRES_REVIEW' in f['detail'] for f in a['data_flags']))

    def test_explicit_duration_and_conflicting_end(self):
        raw=RAW+'\nThời lượng 2 giờ.';p=fixture()
        p['sessions'][0]['evidence']=evidence(raw)
        p['sessions'][0]['candidates'].append(candidate('duration',120,'DURATION','S1',quote='Thời lượng 2 giờ.'))
        a=agent.activity_from_proposal(raw,None,p)
        self.assertIsNone(a['end_time']);self.assertTrue(any(f['status']=='CONFLICT' for f in a['data_flags']))
        p['sessions'][0]['candidates']=[c for c in p['sessions'][0]['candidates'] if c['field']!='end_time']
        self.assertEqual(agent.activity_from_proposal(raw,None,p)['end_time'],'2026-11-20T10:30')

    def test_reversed_interval_withholds_both_endpoints(self):
        p=fixture();c=p['sessions'][0]['candidates'];c[0].update(value='2026-11-20T11:00',components=clock(11));c[1].update(value='2026-11-20T08:30',components=clock(8,30))
        a=agent.activity_from_proposal(RAW,None,p)
        self.assertIsNone(a['start_time']);self.assertIsNone(a['end_time'])

    def test_explicit_points_do_not_treat_question_count_as_points(self):
        raw=RAW+'\nĐược cộng 3 điểm rèn luyện theo tiêu chí 1. Bài thi 20 câu.';p=fixture()
        p['explicit_numbers']=[candidate('points_value',3,'POINTS',quote='Được cộng 3 điểm rèn luyện theo tiêu chí 1.'),candidate('criterion_id',1,'CRITERION',quote='Được cộng 3 điểm rèn luyện theo tiêu chí 1.')]
        a=agent.activity_from_proposal(raw,None,p);self.assertEqual(a['points_value'],3);self.assertEqual(a['criterion_id'],1)
        p['explicit_numbers'][0].update(value=20,evidence=evidence('Bài thi 20 câu.'))
        self.assertIsNone(agent.activity_from_proposal(raw,None,p)['points_value'])

    def test_schema_limits_and_wrong_session_fail_as_structure(self):
        for mutate in [lambda p:p.update(extra=True),lambda p:p['sessions'][0]['candidates'][0].update(session_id='wrong'),lambda p:p['title_candidates'].extend([deepcopy(p['title_candidates'][0]) for _ in range(201)])]:
            p=fixture();mutate(p)
            with self.assertRaises(ValueError):agent.validate_proposal(p)

    def test_structural_repair_is_bounded_and_service_errors_never_retry(self):
        good={'message':{'content':json.dumps(fixture())}}
        with patch.object(agent.ai_provider,'_request',side_effect=[{'message':{'content':'{}'}},good]) as request:
            self.assertEqual(agent.propose(RAW),fixture());self.assertEqual(request.call_count,2)
            messages=request.call_args.args[2]['messages']
            self.assertEqual(messages[-2],{'role':'assistant','content':'{}'})
            self.assertIn('Repair',messages[-1]['content'])
        with patch.object(agent.ai_provider,'_request',return_value={'message':{'content':'{}'}}) as request:
            with self.assertRaises(agent.ExtractionError):agent.propose(RAW)
            self.assertEqual(request.call_count,2)
        with patch.object(agent.ai_provider,'_request',side_effect=OSError('offline')) as request:
            with self.assertRaises(agent.ExtractionError):agent.propose(RAW)
            self.assertEqual(request.call_count,1)

    def test_context_overflow_is_explicit_not_silent_truncation(self):
        with patch.object(agent.ai_provider,'_request') as request:
            with self.assertRaisesRegex(agent.ExtractionError,'ngữ cảnh'):agent.propose('x'*10000)
        request.assert_not_called()


class SourceTests(unittest.TestCase):
    def test_private_ipv4_ipv6_and_mixed_dns_are_refused(self):
        for address in ('127.0.0.1','10.1.2.3','169.254.169.254','::1','::ffff:127.0.0.1'):
            with patch('source_reader.socket.getaddrinfo',return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,'',(address,443))]):
                with self.assertRaises(ValueError):public_target('https://example.com/post')
        with patch('source_reader.socket.getaddrinfo',return_value=[(2,1,6,'',('1.1.1.1',443)),(2,1,6,'',('127.0.0.1',443))]):
            with self.assertRaises(ValueError):public_target('https://example.com/post')

    def test_url_failure_produces_no_activity_and_no_ai_call(self):
        class Blocked:
            def read_post(self,url):return {'text':'preview','complete':False,'correct_post':True}
        with patch('source_reader.public_target',return_value=(None,'example.com',443,'1.1.1.1')),patch.object(agent,'propose') as propose:
            result=agent.import_activity('URL','https://example.com/post',reader=Blocked())
        self.assertEqual(result['status'],'FETCH_FAILED');self.assertIsNone(result['activity']);propose.assert_not_called()

    def test_same_snapshot_text_and_url_have_same_draft(self):
        class Complete:
            def read_post(self,url):return {'text':RAW,'complete':True,'correct_post':True,'resolved_url':url}
        with patch('source_reader.public_target',return_value=(None,'example.com',443,'1.1.1.1')),patch.object(agent,'propose',return_value=fixture()):
            text=agent.import_activity('TEXT',RAW,'https://example.com/post')
            url=agent.import_activity('URL','https://example.com/post',reader=Complete())
        self.assertEqual(text['activity'],url['activity'])

    def test_article_reader_excludes_navigation_script_and_comments(self):
        parser=ArticleText();parser.feed('<h1>Workshop</h1><nav>Menu</nav><div class="entry-content"><p>Nội dung đầy đủ</p><script>BAD</script><p>Dòng cuối đổi lịch.</p></div><aside>Bình luận</aside>')
        self.assertEqual(parser.title(),'Workshop');self.assertEqual(parser.text(),'Nội dung đầy đủ\nDòng cuối đổi lịch.');self.assertTrue(parser.closed)


class ScheduleContractTests(unittest.TestCase):
    def test_half_open_and_missing_time(self):
        a={'activity_id':'A','start_time':'2026-11-20T08:30','end_time':'2026-11-20T11:00'}
        b={'schedule_id':'B','title':'Họp','start_time':'2026-11-20T10:00','end_time':'2026-11-20T12:00'}
        c=check_schedule_conflict(a,b);self.assertEqual(c['result'],'CONFLICT');self.assertEqual(c['overlap_start'],'2026-11-20T10:00');self.assertEqual(c['user_decision'],'DECIDE_LATER')
        b['start_time']='2026-11-20T11:00';self.assertEqual(check_schedule_conflict(a,b)['result'],'NO_CONFLICT')
        b['start_time']=None;self.assertEqual(check_schedule_conflict(a,b)['result'],'UNCERTAIN')

    def test_empty_calendar_and_unresolved_time_need_confirmation(self):
        a=agent.activity_from_proposal(RAW,None,fixture())
        p={'activity':a,'busy':[],'confirmed':True,'schedule_confirmed':False}
        self.assertEqual(compare_reviewed(p)['status'],'insufficient');p['schedule_confirmed']=True
        self.assertEqual(compare_reviewed(p)['status'],'clear')
        a['data_flags'].append({'field':'start_time','status':'MISSING','detail':'MULTIPLE_SESSIONS','values':[]})
        self.assertEqual(compare_reviewed(p)['status'],'insufficient')
