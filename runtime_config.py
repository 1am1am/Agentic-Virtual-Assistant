"""Load explicit startup settings without executing .env as shell code."""
import os
from pathlib import Path

SETTINGS = {'CAMPUSQUEST_AI_PROVIDER', 'GEMINI_API_KEY', 'GEMINI_MODEL', 'GEMINI_FALLBACK', 'GEMINI_URL_READER', 'NHIP_MODEL',
            'NHIP_OLLAMA_URL', 'CAMPUSQUEST_DEMO_CODE', 'CAMPUSQUEST_DAILY_LIMIT', 'CAMPUSQUEST_COMMUNITY_DB'}


def load_local_settings(path=None):
    path = Path(path) if path is not None else Path(__file__).resolve().parent / '.env'
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        return
    for line in lines:
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, sep, value = line.partition('=')
        if sep and key.strip() in SETTINGS:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            os.environ.setdefault(key.strip(), value)
