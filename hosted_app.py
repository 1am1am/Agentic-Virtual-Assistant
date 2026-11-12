"""Explicit authenticated WSGI gateway for a small Render demo.

The existing API continues to bind loopback and validate its own Host/Origin.
Only this entry point accepts an explicitly configured public HTTPS hostname.
"""
import base64
import hmac
import http.client
import os
import re
import threading
from datetime import datetime
from http import HTTPStatus
from urllib.parse import urlsplit

from assistant_core import VN
from server import STATIC, create_server


class HostedApp:
    def __init__(self, hostname, code, daily_limit=100):
        if not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?', hostname) or '..' in hostname:
            raise ValueError('Cần hostname HTTPS chính xác cho bản online.')
        if not isinstance(code, str) or len(code) < 16 or any(c in code for c in '\r\n'):
            raise ValueError('CAMPUSQUEST_DEMO_CODE cần ít nhất 16 ký tự.')
        if not 1 <= daily_limit <= 1000:
            raise ValueError('Hạn mức demo phải từ 1 đến 1000.')
        self.hostname, self.code, self.daily_limit = hostname, code, daily_limit
        self.lock = threading.Lock()
        self.day, self.calls = '', 0
        self.server = create_server(port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.authority = '127.0.0.1:' + str(self.server.server_address[1])

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def __call__(self, env, start):
        def reply(code, message, extra=()):
            data = message.encode()
            start(str(code) + ' ' + HTTPStatus(code).phrase,
                  [('Content-Type', 'text/plain; charset=utf-8'), ('Content-Length', str(len(data))),
                   ('Cache-Control', 'no-store'), ('X-Content-Type-Options', 'nosniff')] + list(extra))
            return [data]
        path = env.get('PATH_INFO', '/')
        if path == '/healthz' and env.get('REQUEST_METHOD') in ('GET', 'HEAD'):
            return reply(200, 'CampusQuest running')
        if env.get('HTTP_HOST', '').lower() not in (self.hostname, self.hostname + ':443'):
            return reply(403, 'Hostname không hợp lệ.')
        auth = env.get('HTTP_AUTHORIZATION', '')
        try:
            raw = base64.b64decode(auth.removeprefix('Basic '), validate=True).decode()
            user, _, code = raw.partition(':')
            allowed = auth.startswith('Basic ') and user == 'campusquest' and hmac.compare_digest(code.encode(), self.code.encode())
        except (ValueError, UnicodeError):
            allowed = False
        if not allowed:
            return reply(401, 'Nhập tài khoản campusquest và mã demo.', [('WWW-Authenticate', 'Basic realm="CampusQuest demo", charset="UTF-8"')])
        origin = env.get('HTTP_ORIGIN')
        if (origin and origin != 'https://' + self.hostname) or env.get('HTTP_SEC_FETCH_SITE') == 'cross-site':
            return reply(403, 'Chỉ nhận yêu cầu từ CampusQuest.')
        method = env.get('REQUEST_METHOD')
        allowed_get = set(STATIC) | {'/api/activities', '/api/health', '/api/drl/rules'}
        allowed_post = {'/api/import', '/api/review-check', '/api/activities/refresh', '/api/activities/community',
                        '/api/drl/estimate', '/api/drl/plan'}
        if not (method == 'GET' and path in allowed_get or method == 'POST' and path in allowed_post):
            return reply(404, 'Không tìm thấy.')
        body = None
        headers = {'Host': self.authority}
        if method == 'POST':
            length = env.get('CONTENT_LENGTH', '')
            if not length.isascii() or not length.isdecimal():
                return reply(400, 'Content-Length không hợp lệ.')
            size = int(length)
            if size > (524288 if path == '/api/import' else 262144):
                return reply(413, 'Dữ liệu quá lớn.')
            body = env['wsgi.input'].read(size)
            if len(body) != size:
                return reply(400, 'Dữ liệu chưa đủ.')
            headers['Content-Type'] = env.get('CONTENT_TYPE', '')
        if path == '/api/import':
            with self.lock:
                day = datetime.now(VN).date().isoformat()
                if day != self.day:
                    self.day, self.calls = day, 0
                if self.calls >= self.daily_limit:
                    return reply(429, 'Bản demo đã hết lượt đọc hôm nay. Thử lại vào ngày mai.')
                self.calls += 1
        query = env.get('QUERY_STRING', '')
        if len(query) > 4096:
            return reply(400, 'Query quá dài.')
        target = path + ('?' + query if query else '')
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_address[1], timeout=165)
        try:
            connection.request(method, target, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
            excluded = {'connection', 'transfer-encoding', 'server', 'date', 'content-length'}
            out_headers = [(k, v) for k, v in response.getheaders() if k.lower() not in excluded]
            out_headers.append(('Content-Length', str(len(data))))
            start(str(response.status) + ' ' + response.reason, out_headers)
            return [data]
        except (OSError, http.client.HTTPException):
            return reply(502, 'Chưa kết nối được backend. Hãy thử lại.')
        finally:
            connection.close()


_app = None
_init_lock = threading.Lock()


def application(environ, start_response):
    global _app
    if _app is None:
        with _init_lock:
            if _app is None:
                from runtime_config import load_local_settings
                load_local_settings()
                import ai_provider
                import gemini_provider
                if ai_provider.active_provider() != 'gemini':
                    raise ValueError('Bản online cần CAMPUSQUEST_AI_PROVIDER=gemini.')
                gemini_provider.configuration()
                _app = HostedApp(os.environ.get('RENDER_EXTERNAL_HOSTNAME', ''), os.environ.get('CAMPUSQUEST_DEMO_CODE', ''),
                                 int(os.environ.get('CAMPUSQUEST_DAILY_LIMIT', '100')))
    return _app(environ, start_response)
