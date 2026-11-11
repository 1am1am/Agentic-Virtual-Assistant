"""Server-side storage for contributions to the shared CampusQuest feed."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from activities import feed_record
from source_reader import source_url_or_none

DEFAULT_DB = Path(__file__).resolve().parent / 'data' / 'community.local.sqlite3'
SOURCE = {'id': 'community', 'name': 'Cộng đồng', 'short': 'CĐ'}


@contextmanager
def database():
    path = Path(os.environ.get('CAMPUSQUEST_COMMUNITY_DB') or DEFAULT_DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5)
    try:
        with db:
            db.execute('''CREATE TABLE IF NOT EXISTS announcements (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, url TEXT,
                time_label TEXT NOT NULL, published_at TEXT NOT NULL
            )''')
            yield db
    finally:
        db.close()


def _field(payload, key, label, limit, *, required=False):
    value = payload.get(key, '')
    if not isinstance(value, str):
        raise ValueError(f'{label} phải là văn bản.')
    value = value.strip()
    if required and not value:
        raise ValueError(f'Hãy nhập {label.lower()}.')
    if len(value) > limit:
        raise ValueError(f'{label} tối đa {limit:,} ký tự.'.replace(',', '.'))
    try:
        value.encode()
    except UnicodeError:
        raise ValueError(f'{label} có ký tự không hợp lệ.') from None
    return value


def _source_link(value):
    url = source_url_or_none(value)
    if url is None:
        return None
    parsed = urlsplit(url)
    host = parsed.hostname
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if (parsed.scheme != 'https' or '\\' in url or '.' not in host
            or host.endswith(('.localhost', '.local', '.internal')) or (ip is not None and not ip.is_global)):
        raise ValueError('Dùng link HTTPS công khai của bài nguồn.')
    return url


def _record(row):
    item_id, title, body, url, time_label, published_at = row
    return feed_record(SOURCE, item_id, title, url, body, published_at, time_label=time_label)


def publish(payload):
    title = _field(payload, 'title', 'Tiêu đề', 300, required=True)
    body = _field(payload, 'text', 'Nội dung', 5000, required=True)
    url = _source_link(_field(payload, 'url', 'Link bài gốc', 2048))
    time_label = _field(payload, 'time_label', 'Thời gian', 240)
    digest = hashlib.sha256(json.dumps([title, body, url, time_label], ensure_ascii=False).encode()).hexdigest()
    item_id = 'community-' + digest[:24]
    with database() as db:
        changed = db.execute('INSERT OR IGNORE INTO announcements VALUES (?, ?, ?, ?, ?, ?)',
                             (item_id, title, body, url, time_label, datetime.now(timezone.utc).isoformat()))
        row = db.execute('SELECT * FROM announcements WHERE id = ?', (item_id,)).fetchone()
    return _record(row), changed.rowcount == 1


def with_community(official):
    if not Path(os.environ.get('CAMPUSQUEST_COMMUNITY_DB') or DEFAULT_DB).exists():
        return official
    try:
        with database() as db:
            rows = db.execute('SELECT * FROM announcements ORDER BY published_at DESC LIMIT 100').fetchall()
    except (sqlite3.Error, OSError):
        return {**official, 'notice': 'Chưa tải được bài cộng đồng. Bạn vẫn có thể xem nguồn trường.'}
    items = [*official['items'], *map(_record, rows)]
    return {**official, 'items': sorted(items, key=lambda item: item.get('published_at') or '', reverse=True)}
