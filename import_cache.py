"""Bounded in-memory reuse of complete TEXT drafts, never failed extractions."""
from collections import OrderedDict
from copy import deepcopy
import hashlib
import json
import os
import threading
import time
import agent_v2

_CACHE = OrderedDict()
_LOCK = threading.Lock()
TTL = 3600
MAX_BYTES = 4 * 1024 * 1024


def import_cached(mode, payload, source_url=None):
    if mode != 'TEXT' or not isinstance(payload, str) or len(payload) > agent_v2.MAX_TEXT:
        return agent_v2.import_activity(mode, payload, source_url)
    config = [os.environ.get(key, '') for key in ('CAMPUSQUEST_AI_PROVIDER', 'GEMINI_MODEL', 'NHIP_MODEL')]
    key = hashlib.sha256(json.dumps([payload, source_url, config, agent_v2.PROMPT_VERSION], ensure_ascii=False).encode()).digest()
    now = time.monotonic()
    with _LOCK:
        for old in list(_CACHE):
            if _CACHE[old][0] <= now:
                del _CACHE[old]
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return deepcopy(_CACHE[key][1])
    result = agent_v2.import_activity(mode, payload, source_url)
    a = result.get('activity') or {}
    # Bản nháp dự phòng khi AI lỗi không được giữ lại: lần sau AI có thể đọc đầy đủ hơn.
    complete = (result['status'] == 'READY' and result.get('reader') != 'structured_fallback'
                and all(a.get(k) for k in ('title', 'start_time', 'end_time')))
    if complete and not any(f.get('field') in ('title', 'start_time', 'end_time') for f in a.get('data_flags', [])):
        size = len(json.dumps(result, ensure_ascii=False).encode())
        if size <= MAX_BYTES:
            with _LOCK:
                _CACHE[key] = (now + TTL, deepcopy(result), size)
                while len(_CACHE) > 32 or sum(entry[2] for entry in _CACHE.values()) > MAX_BYTES:
                    _CACHE.popitem(last=False)
    return result
