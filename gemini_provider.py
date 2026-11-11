"""Explicit Gemini opt-in. Secrets never enter URLs, prompts or response errors."""
import json
import os
import re
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler

DEFAULT_MODEL = 'gemini-3.5-flash-lite'
API_ROOT = 'https://generativelanguage.googleapis.com/v1beta'
_probe_lock = threading.Lock()
_probe = None
_primary_retry_at = 0
_fallback_retry_at = 0
_last_route = None


class GeminiError(RuntimeError):
    def __init__(self, message, code=None, retry_after=60):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise GeminiError('Gemini trả chuyển hướng không được hỗ trợ.')


def configuration():
    key = os.environ.get('GEMINI_API_KEY', '').strip()
    model = os.environ.get('GEMINI_MODEL', DEFAULT_MODEL).strip()
    if not key or any(c.isspace() for c in key):
        raise GeminiError('Chưa cấu hình GEMINI_API_KEY hợp lệ ở backend.')
    if not re.fullmatch(r'gemini-[a-zA-Z0-9.-]{1,100}', model):
        raise GeminiError('Tên model Gemini không hợp lệ.')
    return key, model


def request(path, timeout, payload=None):
    key, _ = configuration()
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
    req = Request(API_ROOT + path, data=data, headers={'x-goog-api-key': key, 'Content-Type': 'application/json',
                                                     'Api-Revision': '2026-05-20'})
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(req, timeout=timeout) as response:
            body = response.read(1_048_577)
    except HTTPError as exc:
        code = exc.code
        try:
            retry_after = max(30, min(3600, int(exc.headers.get('Retry-After', '60'))))
        except (ValueError, TypeError):
            retry_after = 60
        exc.close()
        message = ('Gemini đã hết hạn mức hoặc đang giới hạn lượt gọi. Hãy thử lại sau.' if code == 429 else
                   'Gemini không chấp nhận API key hoặc quyền truy cập model.' if code in (401, 403) else
                   'Model Gemini chưa khả dụng cho API key này.' if code == 404 else
                   'Gemini không xử lý được yêu cầu (HTTP ' + str(code) + ').')
        raise GeminiError(message, code, retry_after) from None
    except (OSError, TimeoutError):
        raise GeminiError('Không kết nối được Gemini trong thời gian chờ. Chưa tạo kết quả mới.') from None
    if len(body) > 1_048_576:
        raise GeminiError('Phản hồi Gemini vượt giới hạn an toàn.')
    try:
        return json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        raise GeminiError('Gemini trả phản hồi không đọc được.') from None


def generation_schema(schema):
    # Bounds expand vendor decoding grammars substantially. The complete local
    # validator still enforces every limit on the actual returned Proposal.
    if isinstance(schema, list):
        return [generation_schema(x) for x in schema]
    if isinstance(schema, dict):
        return {k: generation_schema(v) for k, v in schema.items() if k not in ('maxItems', 'minimum')}
    return schema


def _model_chat(messages, schema, timeout=45):
    _, model = configuration()
    system = '\n'.join(m['content'] for m in messages if m['role'] == 'system')
    contents = [{'role': 'model' if m['role'] == 'assistant' else 'user',
                 'parts': [{'text': m['content']}]} for m in messages if m['role'] != 'system']
    payload = {'systemInstruction': {'parts': [{'text': system}]}, 'contents': contents,
               'generationConfig': {'responseMimeType': 'application/json',
                                    'responseJsonSchema': generation_schema(schema),
                                    'maxOutputTokens': 8192, 'temperature': .2}}
    response = request('/models/' + model + ':generateContent', timeout, payload)
    candidates = response.get('candidates', [])
    if not candidates or candidates[0].get('finishReason') != 'STOP':
        raise GeminiError('Gemini chưa trả bản trích xuất hoàn chỉnh. Chưa tạo bản nháp.')
    content = ''.join(p['text'] for p in candidates[0].get('content', {}).get('parts', [])
                      if isinstance(p, dict) and isinstance(p.get('text'), str) and not p.get('thought'))
    if not content:
        raise GeminiError('Gemini không trả nội dung trích xuất.')
    return {'message': {'content': content}}


def _agent_chat(messages, schema, timeout):
    # Managed Antigravity requires stored interactions. This is disclosed in
    # the privacy details; schedules and API credentials are never input text.
    payload = {'agent': 'antigravity-preview-09-2026',
               'environment': {'type': 'remote', 'network': 'disabled'}, 'store': True, 'tools': [],
               'agent_config': {'type': 'antigravity', 'model': configuration()[1], 'max_total_tokens': 50000},
               'input': 'Return only one JSON Proposal matching this schema. No markdown, tools, web requests or files.\n'
                        + json.dumps(schema, ensure_ascii=False) + '\nInstructions and source messages:\n'
                        + json.dumps(messages, ensure_ascii=False)}
    response = request_agent(payload, timeout)
    if response.get('status') != 'completed':
        raise GeminiError('Phương án đọc dự phòng chưa hoàn tất. Chưa tạo bản nháp.')
    content = interaction_text(response)
    if not content:
        raise GeminiError('Phương án đọc dự phòng không trả nội dung.')
    return {'message': {'content': content}}


def interaction_text(response):
    content = response.get('output_text')
    if not isinstance(content, str):
        outputs = [''.join(part['text'] for part in step.get('content', [])
                           if isinstance(part, dict) and part.get('type') == 'text' and isinstance(part.get('text'), str))
                   for step in response.get('steps', []) if isinstance(step, dict) and step.get('type') == 'model_output']
        content = outputs[-1] if outputs else ''
    return content


def request_agent(payload, timeout):
    global _fallback_retry_at
    if time.monotonic() < _fallback_retry_at:
        raise GeminiError('Lượt đọc tạm thời đã hết. Bạn thử lại sau nhé.', 429)
    try:
        return request('/interactions', timeout, payload)
    except GeminiError as exc:
        if exc.code in (400, 401, 403, 404, 429, 503):
            _fallback_retry_at = time.monotonic() + exc.retry_after
        raise


def chat(messages, schema, timeout=45):
    global _primary_retry_at, _last_route
    fallback = os.environ.get('GEMINI_FALLBACK', 'off') == 'antigravity'
    deadline = time.monotonic() + timeout
    if time.monotonic() >= _primary_retry_at:
        try:
            result = _model_chat(messages, schema, timeout)
            _last_route = 'gemini-model'
            return result
        except GeminiError as exc:
            if exc.code not in (429, 503):
                raise
            _primary_retry_at = time.monotonic() + exc.retry_after
            if not fallback:
                raise
    elif not fallback:
        raise GeminiError('Lượt đọc tạm thời đã hết. Bạn thử lại sau nhé.', 429)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise GeminiError('Đã hết thời gian đọc thông báo. Bạn thử lại sau nhé.')
    result = _agent_chat(messages, schema, remaining)
    _last_route = 'antigravity'
    return {**result, 'used_fallback': True}


def status():
    global _probe
    model = os.environ.get('GEMINI_MODEL', DEFAULT_MODEL)
    result = {'provider': 'gemini', 'model': model, 'available': False, 'processing': 'cloud'}
    try:
        configuration()
        with _probe_lock:
            if _probe and _probe[0] > time.monotonic() and _probe[1] == model:
                result = dict(_probe[2])
            else:
                response = request('/models/' + model, 3)
                result['available'] = 'generateContent' in response.get('supportedGenerationMethods', [])
                if not result['available']:
                    result['reason'] = 'Model không hỗ trợ đọc thông báo.'
                _probe = (time.monotonic() + 60, model, dict(result))
    except GeminiError as exc:
        result['reason'] = str(exc)
    result.update(fallback=os.environ.get('GEMINI_FALLBACK', 'off'), last_route=_last_route)
    if _primary_retry_at > time.monotonic() and (_fallback_retry_at > time.monotonic() or result['fallback'] != 'antigravity'):
        result.update(available=False, reason='Lượt đọc đang tạm giới hạn.')
    return result
