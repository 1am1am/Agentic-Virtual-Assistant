"""Loopback-only PoC HTTP server (Python standard library)."""
import importlib
import ipaddress
import json
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

WEB_ROOT = Path(__file__).resolve().parent / 'web'
STATIC = {'/': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'),
          '/styles.css': ('styles.css', 'text/css'),
          '/workspace.js': ('workspace.js', 'text/javascript'),
          '/feed.js': ('feed.js', 'text/javascript'),
          '/tracker.js': ('tracker.js', 'text/javascript'),
          '/favicon.svg': ('favicon.svg', 'image/svg+xml')}
for _weight in (400, 500, 600, 700):
    STATIC[f'/fonts/be-vietnam-{_weight}.ttf'] = (f'fonts/be-vietnam-{_weight}.ttf', 'font/ttf')
STATIC['/fonts/mali.ttf'] = ('fonts/mali.ttf', 'font/ttf')

VERSION = '0.5.0'
READ_TIMEOUT = 5
POST_PATHS = {'/api/extract', '/api/check', '/api/import', '/api/review-check',
              '/api/activities/refresh', '/api/activities/community',
              '/api/drl/estimate', '/api/drl/plan'}
GET_PATHS = {'/api/health', '/api/activities', '/api/drl/rules'}


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(READ_TIMEOUT)

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (OSError, TimeoutError):
            self.close_connection = True  # Disconnected clients must not generate traces.
        except Exception:
            self.close_connection = True
            try:
                self.respond(500, {'error': 'Local processing failed; no conclusion was produced'})
            except OSError:
                pass

    def parse_request(self):
        if not super().parse_request():
            return False
        try:
            hosts = self.headers.get_all('Host', [])
            origins = self.headers.get_all('Origin', [])
            if len(hosts) != 1 or len(origins) > 1:
                raise ValueError('Ambiguous authority')
            authority = hosts[0]
            target = urlsplit('http://' + authority)
            if (target.netloc != authority or target.path or target.query or target.fragment
                    or target.username is not None or target.password is not None
                    or any(c.isspace() for c in authority) or '%' in authority):
                raise ValueError('Invalid authority')
            hostname = target.hostname
            if hostname != 'localhost' and not ipaddress.ip_address(hostname).is_loopback:
                raise ValueError('External authority')
            if (target.port or 80) != self.server.server_address[1]:
                raise ValueError('Wrong port')
            if origins and origins[0].lower() != ('http://' + authority).lower():
                raise ValueError('Cross-origin request')
            if not self.path.startswith('/') or self.path.startswith('//'):
                raise ValueError('Only origin-form targets supported')
            urlsplit(self.path)  # Validate before routing.
        except (ValueError, TypeError):
            self.close_connection = True
            self.respond(403, {'error': 'Only same-origin loopback requests are allowed'})
            return False
        return True

    def log_message(self, *args):
        """Do not log student text, query strings, source URLs, or requests."""

    def end_headers(self):
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cache-Control', 'no-store')
        super().end_headers()

    def respond(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        # BaseHTTPRequestHandler uses this for malformed requests and unknown verbs.
        if code == 501:
            return self.method_not_allowed()
        self.close_connection = True
        self.respond(code, {'error': 'Invalid HTTP request'})

    def method_not_allowed(self):
        self.close_connection = True
        self.send_response(405)
        allowed = 'POST' if urlsplit(self.path).path in POST_PATHS else 'GET'
        self.send_header('Allow', allowed)
        data = b'{"error": "Method not allowed"}'
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def do_POST(self):
        if self.path not in POST_PATHS:
            self.close_connection = True
            if self.path in STATIC or urlsplit(self.path).path in GET_PATHS:
                return self.method_not_allowed()
            return self.respond(404, {'error': 'Not found'})
        try:
            lengths = self.headers.get_all('Content-Length', [])
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
                raise ValueError('One valid Content-Length is required')
            length = int(lengths[0])
            if length > (524288 if self.path == '/api/import' else 262144):
                self.close_connection = True
                return self.respond(413, {'error': 'Request body exceeds the endpoint limit'})
            if self.headers.get('Transfer-Encoding'):
                raise ValueError('Transfer-Encoding is not supported')
            if self.headers.get_content_type() != 'application/json':
                raise ValueError('Content-Type must be application/json')
            self.connection.settimeout(READ_TIMEOUT)
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError('Incomplete request body')
            def unique_pairs(pairs):
                obj = {}
                for key, value in pairs:
                    if key in obj:
                        raise ValueError('Duplicate JSON keys are not allowed')
                    obj[key] = value
                return obj
            def invalid_constant(value):
                raise ValueError('Non-finite JSON values are not allowed')
            payload = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_pairs,
                                 parse_constant=invalid_constant)
            if not isinstance(payload, dict):
                raise ValueError('JSON payload must be an object')
            if self.path == '/api/activities/community':
                from community import publish
                try:
                    item, created = publish(payload)
                except ValueError as exc:
                    return self.respond(400, {'error': str(exc)})
                return self.respond(201 if created else 200, {'item': item, 'created': created})
            if self.path in ('/api/drl/estimate', '/api/drl/plan'):
                import drl_algo
                try:
                    handler = drl_algo.api_estimate if self.path == '/api/drl/estimate' else drl_algo.api_plan
                    return self.respond(200, handler(payload))
                except ValueError as exc:
                    return self.respond(400, {'error': str(exc)})
            result = self.process_payload(payload)
            self.respond(200, result)
        except (ValueError, UnicodeError, RecursionError, TimeoutError):
            self.close_connection = True
            self.respond(400, {'error': 'Invalid JSON payload, field type, value, or request framing'})
        except Exception:
            self.close_connection = True
            self.respond(500, {'error': 'Local processing failed; no conclusion was produced'})

    def process_payload(self, payload):
        import assistant_core as core
        if self.path == '/api/activities/refresh':
            from activities import refresh
            from community import with_community
            return with_community(refresh())
        if self.path == '/api/import':
            from import_cache import import_cached
            from participation import quiz_or_survey
            mode, source = payload.get('mode'), payload.get('payload')
            started = time.monotonic()
            result = import_cached(mode, source, payload.get('source_url'))
            if result['status'] == 'READY':
                activity = result['activity']
                participation = quiz_or_survey(activity['title'], activity['source_text'])
                if participation:
                    return {**result, 'participation': participation}
            if mode == 'URL' and result['status'] == 'FETCH_FAILED':
                from antigravity_reader import enabled, read_preview
                from source_reader import FetchError, TIMEOUT as SOURCE_TIMEOUT
                remaining = SOURCE_TIMEOUT - (time.monotonic() - started)
                if enabled() and remaining > 1:
                    try:
                        preview = read_preview(source, min(50, remaining))
                    except (TypeError, ValueError, FetchError) as exc:
                        return {**result, 'message': str(exc)}
                    return {**result, 'source_preview': preview,
                            'message': 'Đã đọc được bản xem trước. Hãy đối chiếu bài gốc trước khi tiếp tục.'}
            return result
        if self.path == '/api/review-check':
            from campus_schedule import compare_reviewed
            return compare_reviewed(payload)
        if self.path == '/api/extract':
            text, url = payload.get('text'), payload.get('source_url', '')
            core.validate_extraction(text, url)
            try:
                extractor = importlib.import_module('orchestration').extract_announcement
            except ImportError:
                result = core.extract_announcement(text, url)
                result['warnings'].append('Rules fallback: orchestration module unavailable')
            else:
                result = extractor({'text': text, 'source_url': url})
        else:
            result = core.check_schedule(payload.get('event'), payload.get('busy'),
                                         payload.get('schedule_confirmed', False))
        return result

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in POST_PATHS:
            return self.method_not_allowed()
        if path == '/api/drl/rules':
            import drl_algo
            query = parse_qs(urlsplit(self.path).query)
            try:
                return self.respond(200, drl_algo.catalog(query.get('rule_set', [drl_algo.DEFAULT_RULE_SET])[0]))
            except ValueError as exc:
                return self.respond(400, {'error': str(exc)})
        if path == '/api/activities':
            from activities import snapshot
            from community import with_community
            return self.respond(200, with_community(snapshot()))
        if path in STATIC:
            filename, mime = STATIC[path]
            data = (WEB_ROOT / filename).read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', mime + '; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path != '/api/health':
            return self.respond(404, {'error': 'Not found'})
        try:
            ai = importlib.import_module('ai_provider').proposal_status()
        except Exception:
            ai = {'available': False, 'reason': 'AI provider unavailable'}
        self.respond(200, dict(ok=True, engine='agent-v2', version=VERSION, ai=ai))


def create_server(host='127.0.0.1', port=0):
    if host == 'localhost':
        host = '127.0.0.1'  # Never trust DNS when choosing the listening interface.
    address = ipaddress.ip_address(host)
    if not address.is_loopback:
        raise ValueError('Only numeric loopback or localhost binds are allowed')
    class LocalServer(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    return LocalServer((str(address), port), Handler)


def main():
    from runtime_config import load_local_settings
    load_local_settings()
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    try:
        server = create_server(args.host, args.port)
    except (ValueError, OSError, OverflowError):
        parser.error('Unable to bind: use an available port and numeric loopback/localhost host')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
