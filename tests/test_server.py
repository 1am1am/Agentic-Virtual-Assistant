"""Real loopback HTTP tests; no third-party packages or persisted messages."""
import http.client
import importlib
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
from pathlib import Path


class ServerTests(unittest.TestCase):
    def start_server(self):
        self.assertTrue(Path('server.py').exists(), 'HTTP server module needed')
        self.server = importlib.import_module('server').create_server(port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.port = self.server.server_address[1]

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        response = c.getresponse()
        data = response.read()
        result = response.status, dict(response.getheaders()), data
        c.close()
        return result

    def post(self, path, payload, headers=None):
        h = {'Content-Type': 'application/json'}
        h.update(headers or {})
        return self.request('POST', path, json.dumps(payload), h)

    def test_api_extract_and_check_round_trip(self):
        # HTTP contract tests must not depend on the workstation's live model.
        from ai_provider import AIUnavailable
        fallback = patch('ai_provider.extract', side_effect=AIUnavailable('Test rules fallback'))
        fallback.start()
        self.addCleanup(fallback.stop)
        self.start_server()
        code, _, data = self.post('/api/extract', {'text': 'Title: Workshop AI', 'source_url': ''})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data)['title'], 'Workshop AI')
        payload = dict(event=dict(title='AI', start='2026-11-08T09:00:00+07:00',
                       end='2026-11-08T11:00:00+07:00', confirmed=True, time_confirmed=True),
                       busy=[], schedule_confirmed=True)
        code, _, data = self.post('/api/check', payload)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data)['status'], 'clear')

    def test_community_post_is_shared_and_duplicate_submission_is_idempotent(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {
            'CAMPUSQUEST_COMMUNITY_DB': str(Path(folder) / 'community.sqlite3'),
        }):
            self.start_server()
            path = '/api/activities/community'
            payload = {'title': 'Seminar cộng đồng', 'text': 'Chia sẻ kinh nghiệm làm đồ án.', 'time_label': '09:00 ngày 20/11'}
            code, _, raw = self.post(path, payload)
            self.assertEqual(code, 201)
            item = json.loads(raw)['item']
            self.assertIsNone(item['url'])
            self.assertEqual(item['source_id'], 'community')
            self.assertEqual(item['source_time'], payload['time_label'])
            code, _, raw = self.request('GET', '/api/activities')
            self.assertEqual(code, 200)
            self.assertIn(item, json.loads(raw)['items'])
            code, _, raw = self.post(path, payload)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(raw), {'item': item, 'created': False})
            self.assertEqual(self.post(path, {**payload, 'url': 'javascript:alert(1)'})[0], 400)
            self.assertEqual(self.post(path, {**payload, 'text': '   '})[0], 400)

    def test_invalid_json_schema_and_body_limits_are_structured_errors(self):
        self.start_server()
        for path, payload in [('/api/extract', []), ('/api/extract', {}),
                              ('/api/extract', {'text': 5}), ('/api/extract', {'text':'x'*20001}),
                              ('/api/check', {'event':[], 'busy':[]}),
                              ('/api/check', {'event':{}, 'busy':{}})]:
            with self.subTest(path=path, payload_type=type(payload)):
                code, _, data = self.post(path, payload)
                self.assertEqual(code, 400)
                self.assertIsInstance(json.loads(data)['error'], str)
        for body in ('{', 'null', '{"text": NaN}', '{"text": "a", "text": "b"}'):
            code, _, data = self.request('POST', '/api/extract', body, {'Content-Type':'application/json'})
            self.assertEqual(code, 400)
            self.assertIn('error', json.loads(data))
        code, _, data = self.request('POST', '/api/extract', 'x'*262145, {'Content-Type':'application/json'})
        self.assertEqual(code, 413)
        self.assertIn('error', json.loads(data))
        code, _, data = self.request('POST', '/api/extract', '{}', {'Content-Type':'text/plain'})
        self.assertEqual(code, 400)

    def test_allowlisted_static_files_only(self):
        self.start_server()
        for route, filename, mime in [('/', 'index.html', 'text/html'),
                                      ('/app.js', 'app.js', 'text/javascript'),
                                      ('/styles.css', 'styles.css', 'text/css')]:
            with self.subTest(route=route):
                code, headers, data = self.request('GET', route)
                self.assertEqual(code, 200)
                self.assertEqual(data, (Path('web') / filename).read_bytes())
                self.assertIn(mime, headers['Content-Type'])
        for route in ('/missing', '/server.py', '/../server.py', '/%2e%2e/server.py', '/web/index.html'):
            code, _, data = self.request('GET', route)
            self.assertEqual(code, 404)
            self.assertIn('error', json.loads(data))

    def test_course_search_endpoint_is_removed(self):
        self.start_server()
        self.assertEqual(self.request('GET', '/api/knowledge?q=test')[0], 404)

    def test_routes_and_methods_are_rejected_before_body_processing(self):
        self.start_server()
        for path in ('/missing', '/api/check/extra', '/api/extract?other=1'):
            code, _, data = self.request('POST', path, '{', {'Content-Type': 'text/plain'})
            self.assertEqual(code, 404)
            self.assertIn('error', json.loads(data))
        for method, path in [('GET', '/api/check'), ('GET', '/api/extract'),
                             ('POST', '/'), ('POST', '/api/health'),
                             ('PUT', '/api/check'), ('DELETE', '/'),
                             ('PATCH', '/api/extract'), ('OPTIONS', '/api/extract'),
                             ('BREW', '/')]:
            with self.subTest(method=method, path=path):
                code, headers, data = self.request(method, path)
                self.assertEqual(code, 405)
                self.assertIn('error', json.loads(data))
                self.assertIn('Allow', headers)
                self.assertNotIn('Access-Control-Allow-Origin', headers)
        code, _, data = self.request('HEAD', '/')
        self.assertEqual(code, 405)
        self.assertEqual(data, b'')

    def test_host_and_origin_are_restricted_to_actual_loopback_authority(self):
        self.start_server()
        for host in (f'127.0.0.1:{self.port}', f'localhost:{self.port}', f'[::1]:{self.port}'):
            code, _, _ = self.request('GET', '/', headers={'Host': host, 'Origin': 'http://' + host})
            self.assertEqual(code, 200)
        for host in ('evil.example', f'evil.example:{self.port}', '127.0.0.1',
                     f'127.0.0.1:{self.port + 1}', f'127.0.0.1:{self.port}@evil.example',
                     f'localhost.evil:{self.port}', f'0.0.0.0:{self.port}', f'[2001:db8::1]:{self.port}'):
            with self.subTest(host=host):
                code, _, data = self.request('GET', '/', headers={'Host': host})
                self.assertEqual(code, 403)
                self.assertIn('error', json.loads(data))
        for origin in ('null', 'https://127.0.0.1:' + str(self.port),
                       'http://evil.example', f'http://localhost:{self.port}',
                       f'http://127.0.0.1:{self.port + 1}',
                       f'http://127.0.0.1:{self.port}/path',
                       f'http://user@127.0.0.1:{self.port}'):
            with self.subTest(origin=origin):
                code, headers, data = self.post('/api/extract', {'text': 'private'}, {'Origin': origin})
                self.assertEqual(code, 403)
                self.assertIn('error', json.loads(data))
                self.assertNotIn('Access-Control-Allow-Origin', headers)

    def test_bind_is_loopback_only_with_ipv6_support(self):
        import server
        for host in ('0.0.0.0', '::', '192.0.2.1', 'example.com', 'localhost.evil'):
            with self.subTest(host=host):
                try:
                    bound = server.create_server(host=host, port=0)
                except ValueError:
                    pass
                else:
                    bound.server_close()
                    self.fail('Non-loopback bind must raise ValueError')
        for host in ('localhost', '127.0.0.1', '::1'):
            with self.subTest(host=host):
                try:
                    bound = server.create_server(host=host, port=0)
                except OSError as exc:
                    if host == '::1' and exc.errno in (97, 99):
                        continue  # IPv6 is not enabled on this host.
                    raise
                self.assertIn(bound.server_address[0], ('127.0.0.1', '::1'))
                thread = threading.Thread(target=bound.serve_forever, daemon=True)
                thread.start()
                try:
                    conn = http.client.HTTPConnection(host, bound.server_address[1], timeout=3)
                    conn.request('GET', '/')
                    self.assertEqual(conn.getresponse().status, 200)
                    conn.close()
                finally:
                    bound.shutdown()
                    bound.server_close()
                    thread.join(3)

    def test_idle_and_partial_requests_have_socket_read_deadlines(self):
        import socket
        import server
        from unittest.mock import patch
        # Short deadline keeps this real-socket regression fast.
        with patch.object(server, 'READ_TIMEOUT', 0.15, create=True):
            self.start_server()
            for prefix in (b'', b'GET / HTTP/1.1\r\nHost: ',
                           (f'POST /api/extract HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n'
                            'Content-Type: application/json\r\nContent-Length: 20\r\n\r\n{').encode()):
                with self.subTest(prefix=prefix), socket.create_connection(('127.0.0.1', self.port), 1) as sock:
                    sock.settimeout(1)
                    if prefix:
                        sock.sendall(prefix)
                    received = b''
                    while True:
                        chunk = sock.recv(4096)
                        if not chunk:
                            break
                        received += chunk
                    if b'POST' in prefix:
                        self.assertIn(b'400', received)
                        self.assertIn(b'error', received)
            self.assertEqual(self.request('GET', '/')[0], 200)

    def test_unexpected_handler_failures_are_private_structured_errors(self):
        import contextlib
        import io
        from unittest.mock import patch
        self.start_server()
        output = io.StringIO()
        with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
            with patch.object(Path, 'read_bytes', side_effect=RuntimeError('PRIVATE STUDENT TEXT')):
                code, _, data = self.request('GET', '/')
                self.assertEqual(code, 500)
                self.assertIn('error', json.loads(data))
                self.assertNotIn(b'PRIVATE', data)
            with patch('agent_v2.import_activity', side_effect=RuntimeError('PRIVATE STUDENT TEXT')):
                code, _, data = self.post('/api/import', {'mode': 'TEXT', 'payload': 'PRIVATE STUDENT TEXT'})
                self.assertEqual(code, 500)
                self.assertNotIn(b'PRIVATE', data)
            with patch('orchestration.extract_announcement', side_effect=RuntimeError('PRIVATE STUDENT TEXT')):
                code, _, data = self.post('/api/extract', {'text': 'PRIVATE STUDENT TEXT'})
                self.assertEqual(code, 500)
                self.assertNotIn(b'PRIVATE', data)
        self.assertEqual(output.getvalue(), '')

    def test_cli_serves_on_requested_port_and_interrupts_cleanly(self):
        import signal
        import socket
        import subprocess
        import sys
        import time
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        process = subprocess.Popen([sys.executable, str(Path('server.py').resolve()), '--port', str(port)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   cwd=Path.home())
        try:
            deadline = time.monotonic() + 3
            ready = False
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=0.2)
                    conn.request('GET', '/')
                    response = conn.getresponse()
                    ready = response.status == 200 and b'<!doctype html>' in response.read().lower()
                    conn.close()
                    if ready:
                        break
                except OSError:
                    time.sleep(0.03)
            self.assertTrue(ready, 'CLI must actually start the HTTP server')
            process.send_signal(signal.SIGINT)
            stdout, stderr = process.communicate(timeout=3)
            self.assertEqual(process.returncode, 0, stderr)
            self.assertNotIn('Traceback', stdout + stderr)
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=3)

    def test_raw_framing_and_ambiguous_authorities_are_rejected(self):
        import socket
        self.start_server()
        authority = f'Host: 127.0.0.1:{self.port}\r\n'
        cases = [
            ('GET / HTTP/1.1\r\n\r\n', 403),
            ('GET / HTTP/1.1\r\n' + authority * 2 + '\r\n', 403),
            ('GET / HTTP/1.1\r\n' + authority + 'Origin: null\r\nOrigin: null\r\n\r\n', 403),
            ('POST /api/extract HTTP/1.1\r\n' + authority +
             'Content-Type: application/json\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}', 400),
            ('POST /api/extract HTTP/1.1\r\n' + authority +
             'Content-Type: application/json\r\nContent-Length: 2\r\nTransfer-Encoding: chunked\r\n\r\n{}', 400),
            ('POST /api/extract HTTP/1.1\r\n' + authority +
             'Content-Type: application/json\r\nContent-Length: -2\r\n\r\n', 400),
            ('POST /missing HTTP/1.1\r\n' + authority +
             'Content-Length: 999999\r\n\r\n', 404),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw), socket.create_connection(('127.0.0.1', self.port), 2) as sock:
                sock.sendall(raw.encode())
                response = http.client.HTTPResponse(sock)
                response.begin()
                self.assertEqual(response.status, expected)
                self.assertIn('error', json.loads(response.read()))

    def test_health_delegates_provider_status_without_echoing_failures(self):
        from unittest.mock import patch
        self.start_server()
        with patch('ai_provider.proposal_status', return_value={'available': True, 'model': 'test-local'}):
            self.assertEqual(json.loads(self.request('GET', '/api/health')[2])['ai'],
                             {'available': True, 'model': 'test-local'})
        with patch('ai_provider.proposal_status', side_effect=RuntimeError('PRIVATE')):
            code, _, data = self.request('GET', '/api/health')
            self.assertEqual(code, 200)
            self.assertFalse(json.loads(data)['ai']['available'])
            self.assertNotIn(b'PRIVATE', data)

    def test_activity_import_and_review_contract_are_served_without_lecture_api(self):
        self.start_server()
        code, _, data = self.post('/api/import', {'mode': 'TEXT', 'payload': '  '})
        imported = json.loads(data)
        self.assertEqual(code, 200)
        self.assertEqual(imported['status'], 'READY')
        self.assertEqual(len(imported['activity']), 11)
        self.assertEqual(imported['activity']['source_text'], '  ')
        self.assertIsNone(imported['activity']['start_time'])
        code, _, data = self.post('/api/review-check', {
            'activity': imported['activity'], 'busy': [],
            'confirmed': False, 'schedule_confirmed': False})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data)['status'], 'insufficient')
        self.assertEqual(self.request('GET', '/api/knowledge?q=test')[0], 404)

    def test_drl_rules_estimate_and_plan_endpoints(self):
        self.start_server()
        code, _, data = self.request('GET', '/api/drl/rules?rule_set=HCMUS_DRAFT_2026')
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data)['caps']['3'], 20)
        self.assertEqual(self.request('GET', '/api/drl/rules?rule_set=X')[0], 400)
        profile = {'rule_set': 'HCMUS_2020_QD1028', 'scores': {'1': 20, '2': 15, '3': 10, '4': 20, '5': 5},
                   'window_start': '2024-09-16', 'window_end': '2025-02-23'}
        act = {'id': 'A1', 'name': 'Hiến máu', 'criterion_id': '4.2', 'date': '2024-11-20', 'evidence': []}
        code, _, data = self.post('/api/drl/estimate', {'activity': act, 'profile': profile})
        result = json.loads(data)
        self.assertEqual((code, result['awarded'], result['new_total'], result['label']), (200, 5, 75, 'Tràn trần'))
        code, _, data = self.post('/api/drl/estimate', {'activity': act, 'profile': profile, 'planning': False})
        self.assertEqual(json.loads(data)['label'], 'Chưa đủ căn cứ')
        code, _, data = self.post('/api/drl/plan', {'activities': [act, {**act, 'id': 'A2', 'criterion_id': '1.9'}], 'profile': profile})
        plan = json.loads(data)
        self.assertEqual((code, plan['final_total'], plan['final_grade']), (200, 80, 'Tốt'))
        code, _, data = self.post('/api/drl/estimate', {'activity': act, 'profile': {**profile, 'penalty': 3}})
        self.assertEqual(code, 400)
        self.assertIn('penalty', json.loads(data)['error'])
        self.assertEqual(self.request('GET', '/api/drl/plan')[0], 405)
        self.assertEqual(self.post('/api/drl/rules', {})[0], 405)
        code, headers, _ = self.request('GET', '/tracker.js')
        self.assertEqual(code, 200)
        self.assertTrue(headers['Content-Type'].startswith('text/javascript'))

    def test_health_and_security_headers(self):
        self.start_server()
        code, headers, data = self.request('GET', '/api/health')
        self.assertEqual(code, 200)
        obj = json.loads(data)
        self.assertTrue(obj['ok'])
        self.assertEqual(obj['engine'], 'agent-v2')
        self.assertEqual(obj['version'], '0.5.0')
        self.assertIn('ai', obj)
        self.assertIn("default-src 'self'", headers['Content-Security-Policy'])
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertNotIn('Access-Control-Allow-Origin', headers)
