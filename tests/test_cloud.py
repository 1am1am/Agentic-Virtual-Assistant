import base64
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import unicodedata

import agent_v2 as agent
import gemini_provider as gemini
import import_cache
from hosted_app import HostedApp
from runtime_config import load_local_settings
from test_agent_v2 import RAW, fixture, evidence


class UnicodeAndContextTests(unittest.TestCase):
    def test_canonical_vietnamese_quotes_preserve_original_offsets_and_source(self):
        raw=unicodedata.normalize('NFD',RAW)
        a=agent.activity_from_proposal(raw,None,fixture())
        self.assertEqual(a['source_text'],raw)
        self.assertEqual(a['location'],'Hội trường I')
        self.assertEqual(a['start_time'],'2026-11-20T08:30')
        text=unicodedata.normalize('NFD','Hội trường I')+' / Hội trường I'
        span=agent._spans([{'quote':'Hội trường I','occurrence':2}],text)[0]
        self.assertEqual(span[0],text.index(' / ')+3)
        self.assertEqual(text[span[0]:span[1]],span[2])
        with self.assertRaises(ValueError):agent._spans([{'quote':'Hoi truong I','occurrence':1}],text)

    def test_registration_window_never_poisons_verified_event_fields(self):
        raw=RAW+'\nHạn đăng ký 08:00 ngày 19/11/2026.'
        p=fixture()
        other=deepcopy(p['sessions'][0]);other.update(session_id='REGISTER',kind='WINDOW',evidence=evidence('AI invented this session quote'))
        for c in other['candidates']:c['session_id']='REGISTER'
        p['sessions'].append(other)
        a=agent.activity_from_proposal(raw,None,p)
        self.assertEqual(a['start_time'],'2026-11-20T08:30')
        self.assertFalse(any('MULTIPLE_SESSIONS' in f['detail'] for f in a['data_flags']))
        p=fixture();context=deepcopy(p['sessions'][0]['candidates'][0]);context['role']='CHECK_IN'
        p['sessions'][0]['candidates'].append(context)
        self.assertEqual(agent.activity_from_proposal(RAW,None,p)['start_time'],'2026-11-20T08:30')

    def test_invalid_fixed_session_remains_uncertain_without_claiming_multiple_sessions(self):
        p=fixture();p['sessions'][0]['evidence']=evidence('invented')
        a=agent.activity_from_proposal(RAW,None,p)
        self.assertIsNone(a['start_time'])
        self.assertFalse(any('MULTIPLE_SESSIONS' in f['detail'] for f in a['data_flags']))


class GeminiTests(unittest.TestCase):
    def setUp(self):
        env=patch.dict(os.environ,{'GEMINI_API_KEY':'fake-test-key','GEMINI_MODEL':'gemini-3.5-flash-lite','GEMINI_FALLBACK':'antigravity'})
        env.start();self.addCleanup(env.stop)
        for attr in ('_primary_retry_at','_fallback_retry_at','_last_route','_probe'):
            p=patch.object(gemini,attr,None if attr in ('_last_route','_probe') else 0);p.start();self.addCleanup(p.stop)

    def test_structured_generation_and_stop_gate(self):
        response={'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':'{}'}]}}]}
        with patch.object(gemini,'request',return_value=response) as request:
            self.assertEqual(gemini.chat([{'role':'system','content':'rules'},{'role':'user','content':'source'}],agent.PROPOSAL_SCHEMA)['message']['content'],'{}')
            payload=request.call_args.args[2]
            self.assertNotIn('fake-test-key',json.dumps(payload))
            self.assertEqual(payload['generationConfig']['responseMimeType'],'application/json')
        with patch.object(gemini,'request',return_value={'candidates':[{'finishReason':'MAX_TOKENS'}]}):
            with self.assertRaises(gemini.GeminiError):gemini._model_chat([],{},1)

    def test_quota_fallback_is_bounded_and_primary_obeys_cooldown(self):
        result={'message':{'content':'{}'}}
        with patch.object(gemini,'_model_chat',side_effect=gemini.GeminiError('quota',429,60)) as primary,patch.object(gemini,'_agent_chat',return_value=result) as fallback:
            self.assertEqual(gemini.chat([],{}),{**result,'used_fallback':True})
            self.assertEqual(gemini.chat([],{}),{**result,'used_fallback':True})
            self.assertEqual(primary.call_count,1);self.assertEqual(fallback.call_count,2)
        gemini._primary_retry_at=0
        with patch.object(gemini,'_model_chat',side_effect=gemini.GeminiError('bad key',403)),patch.object(gemini,'_agent_chat') as fallback:
            with self.assertRaises(gemini.GeminiError):gemini.chat([],{})
            fallback.assert_not_called()

    def test_both_quotas_exhausted_stop_without_a_retry_loop(self):
        with patch.object(gemini,'_model_chat',side_effect=gemini.GeminiError('quota',429)) as primary,patch.object(gemini,'request',side_effect=gemini.GeminiError('quota',429)) as fallback:
            for _ in range(3):
                with self.assertRaises(gemini.GeminiError):gemini.chat([],{})
            self.assertEqual(primary.call_count,1);self.assertEqual(fallback.call_count,1)

    def test_agent_has_no_tools_and_explicit_retention_and_token_budget(self):
        with patch.object(gemini,'request',return_value={'status':'completed','steps':[{'type':'thought','summary':[{'type':'text','text':'ignore'}]},{'type':'model_output','content':[{'type':'text','text':'{}'}]}]}) as request:
            self.assertEqual(gemini._agent_chat([],{},1)['message']['content'],'{}')
            payload=request.call_args.args[2]
            self.assertEqual(payload['tools'],[]);self.assertTrue(payload['store'])
            self.assertEqual(payload['environment']['network'],'disabled')
            self.assertEqual(payload['agent_config']['max_total_tokens'],50000)
            self.assertNotIn('fake-test-key',json.dumps(payload))

    def test_secret_header_not_url_or_error_and_no_redirects(self):
        class Response:
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,n):return b'{}'
        with patch.object(gemini,'build_opener') as opener:
            opener.return_value.open.return_value=Response()
            gemini.request('/models/test',1)
            request=opener.return_value.open.call_args.args[0]
            self.assertNotIn('fake-test-key',request.full_url)
            self.assertEqual(request.get_header('X-goog-api-key'),'fake-test-key')
        with self.assertRaises(gemini.GeminiError):gemini.NoRedirect().redirect_request(None,None,302,'',{},'https://other.test')

    def test_local_env_is_allowlisted_and_never_overwrites_runtime_env(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'.env';p.write_text('GEMINI_MODEL="gemini-test"\nHOME=bad\nGEMINI_API_KEY=new\n')
            with patch.dict(os.environ,{'GEMINI_API_KEY':'existing'}):
                home=os.environ.get('HOME');load_local_settings(p)
                self.assertEqual(os.environ['GEMINI_API_KEY'],'existing')
                self.assertEqual(os.environ['GEMINI_MODEL'],'gemini-3.5-flash-lite')
                self.assertEqual(os.environ.get('HOME'),home)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.cache=patch.object(import_cache,'_CACHE',import_cache.OrderedDict());self.cache.start();self.addCleanup(self.cache.stop)

    def test_only_complete_text_results_are_reused_and_edits_invalidate(self):
        a=agent.activity_from_proposal(RAW,None,fixture())
        ready={'status':'READY','activity':a,'message':'ready'}
        with patch.object(agent,'import_activity',return_value=ready) as extract:
            first=import_cache.import_cached('TEXT',RAW);first['activity']['title']='local edit'
            self.assertEqual(import_cache.import_cached('TEXT',RAW)['activity']['title'],'Workshop AI')
            self.assertEqual(extract.call_count,1)
            import_cache.import_cached('TEXT',RAW+'edited');self.assertEqual(extract.call_count,2)
        with patch.object(agent,'import_activity',return_value={'status':'EXTRACTION_FAILED','activity':None}) as extract:
            import_cache.import_cached('TEXT','failure');import_cache.import_cached('TEXT','failure');self.assertEqual(extract.call_count,2)


class HostedTests(unittest.TestCase):
    def setUp(self):
        self.app=HostedApp('campusquest.example','test-only-demo-code-1234',daily_limit=1)
        self.addCleanup(self.app.close)

    def call(self,path='/',auth=True,method='GET',origin=None,body=b''):
        env={'PATH_INFO':path,'REQUEST_METHOD':method,'HTTP_HOST':'campusquest.example','wsgi.input':io.BytesIO(body),'CONTENT_LENGTH':str(len(body)),'CONTENT_TYPE':'application/json'}
        if auth:env['HTTP_AUTHORIZATION']='Basic '+base64.b64encode(b'campusquest:test-only-demo-code-1234').decode()
        if origin:env['HTTP_ORIGIN']=origin
        result={}
        def start(status,headers):result.update(status=int(status.split()[0]),headers=dict(headers))
        result['body']=b''.join(self.app(env,start));return result

    def test_public_entry_requires_auth_but_healthcheck_and_assets_work(self):
        self.assertEqual(self.call(auth=False)['status'],401)
        self.assertEqual(self.call('/healthz',auth=False)['status'],200)
        self.assertIn(b'CampusQuest',self.call()['body'])
        self.assertEqual(self.call('/.env')['status'],404)
        self.assertEqual(self.call('/api/extract',method='POST')['status'],404)
        self.assertEqual(self.call(origin='https://evil.test')['status'],403)

    def test_demo_daily_limit_and_existing_api_contract_survive_proxy(self):
        payload=json.dumps({'mode':'TEXT','payload':' '}).encode()
        first=self.call('/api/import',method='POST',body=payload)
        self.assertEqual(first['status'],200)
        self.assertEqual(json.loads(first['body'])['status'],'READY')
        self.assertEqual(self.call('/api/import',method='POST',body=payload)['status'],429)

    def test_drl_and_tracker_routes_are_served_through_the_gateway(self):
        self.assertEqual(self.call('/tracker.js')['status'],200)
        self.assertEqual(json.loads(self.call('/api/drl/rules')['body'])['caps']['1'],30)
        body=json.dumps({'activities':[],'profile':{'scores':{'1':10}}}).encode()
        out=self.call('/api/drl/plan',method='POST',body=body)
        self.assertEqual((out['status'],json.loads(out['body'])['final_total']),(200,10))
        # ĐRL không tiêu tốn lượt đọc thông báo của bản demo.
        self.assertEqual(self.app.calls,0)
