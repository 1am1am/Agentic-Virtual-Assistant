"""Bounded read-only public-article adapter for CampusQuest URL imports.

Static article containers and the CTSV public article API are supported.
Dynamic/authenticated social pages fail closed; this adapter does not claim to
operate a rendered browser, expand Facebook captions or perform OCR.
"""
from datetime import datetime, timezone
import hashlib
from html import unescape
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import re
import queue
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit, urljoin, quote

MAX_ACTIONS, TIMEOUT, MAX_BYTES = 12, 60, 2 * 1024 * 1024
_DNS_SLOTS = threading.BoundedSemaphore(4)


class FetchError(RuntimeError):
    pass


def source_url_or_none(value):
    if value is None or value == '':
        return None
    if not isinstance(value, str):
        raise TypeError('Link nguồn phải là văn bản.')
    if len(value) > 2048 or any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError('Link nguồn không hợp lệ.')
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError()
        parsed.port
    except ValueError:
        raise ValueError('Cần link bài đăng HTTP(S) đầy đủ, không chứa thông tin đăng nhập.') from None
    return value


def _resolve(host, port, timeout):
    if not _DNS_SLOTS.acquire(blocking=False):
        raise FetchError('Bộ đọc nguồn đang bận. Bạn thử lại sau nhé.')
    result = queue.Queue(maxsize=1)
    def worker():
        try:
            result.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError as exc:
            result.put(exc)
        finally:
            _DNS_SLOTS.release()
    threading.Thread(target=worker, daemon=True).start()
    try:
        addresses = result.get(timeout=max(.05, min(5, timeout)))
    except queue.Empty as exc:
        raise FetchError('Tra cứu địa chỉ nguồn quá thời gian chờ.') from exc
    if isinstance(addresses, OSError):
        raise addresses
    return addresses


def public_target(value, timeout=5):
    url = source_url_or_none(value)
    if url is None:
        raise ValueError('Hãy nhập link bài đăng.')
    parsed = urlsplit(url)
    host = parsed.hostname.encode('idna').decode().lower()
    if host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')):
        raise ValueError('Chỉ đọc link công khai; không truy cập địa chỉ nội bộ.')
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    try:
        addresses = list(dict.fromkeys(item[4][0] for item in _resolve(host, port, timeout)))
    except OSError as exc:
        raise FetchError('Không tìm được máy chủ của bài đăng. Bạn có thể thử lại hoặc dán nội dung.') from exc
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError('Chỉ đọc link công khai; không truy cập địa chỉ nội bộ.')
    return parsed, host, port, addresses[0]


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, port, address, timeout):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        sock = socket.create_connection((self.address, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host, port, address, timeout):
        super().__init__(host, port, timeout=timeout)
        self.address = address

    def connect(self):
        self.sock = socket.create_connection((self.address, self.port), self.timeout)


class PublicPostReader:
    def __init__(self, deadline=None):
        self.actions = 0
        self.deadline = deadline or time.monotonic() + TIMEOUT

    def get(self, url):
        for _ in range(MAX_ACTIONS):
            self.actions += 1
            if self.actions > MAX_ACTIONS or time.monotonic() >= self.deadline:
                raise FetchError('Đọc nguồn quá giới hạn. Bạn thử lại hoặc dán toàn văn.')
            parsed, host, port, address = public_target(url, self.deadline - time.monotonic())
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise FetchError('Đọc nguồn quá thời gian chờ.')
            cls = _PinnedHTTPS if parsed.scheme == 'https' else _PinnedHTTP
            connection = cls(host, port, address, min(10, remaining))
            try:
                connection.request('GET', (parsed.path or '/') + ('?' + parsed.query if parsed.query else ''),
                    headers={'User-Agent': 'CampusQuest-PoC/0.2 (read-only public article)', 'Accept': 'text/html,application/json', 'Accept-Encoding': 'identity'})
                transport = connection.sock
                response = connection.getresponse()
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader('Location')
                    if not location:
                        raise FetchError('Nguồn chuyển hướng không hợp lệ.')
                    url = urljoin(url, location)
                    continue  # Resolve and pin the new public destination again.
                if response.status != 200:
                    raise FetchError('Nguồn không đọc được hoặc yêu cầu quyền truy cập. Hãy dán nội dung bài đăng.')
                chunks, total = [], 0
                while True:
                    if time.monotonic() >= self.deadline:
                        raise FetchError('Đọc nguồn quá thời gian chờ.')
                    transport.settimeout(max(.1, min(10, self.deadline - time.monotonic())))
                    part = response.read1(min(65536, MAX_BYTES + 1 - total))
                    if not part:
                        break
                    chunks.append(part)
                    total += len(part)
                    if total > MAX_BYTES:
                        raise FetchError('Nội dung nguồn quá lớn; chưa lấy đủ toàn văn.')
                return b''.join(chunks).decode('utf-8', errors='strict'), url, response.getheader('Content-Type', '')
            finally:
                connection.close()
        raise FetchError('Nguồn chuyển hướng quá nhiều lần.')

    def read_post(self, url):
        parsed, host, _, _ = public_target(url)
        if host == 'facebook.com' or host.endswith('.facebook.com') or host == 'fb.watch':
            raise FetchError('Chưa xác minh được toàn caption Facebook trong bộ đọc hiện tại. Hãy mở bài, chọn Xem thêm rồi dán toàn văn.')
        if re.search(r'/(?:login|signin|register)(?:/|$)', parsed.path, re.I) or parsed.path in ('', '/'):
            raise FetchError('Cần link của một bài đăng cụ thể, không phải trang chủ hoặc trang đăng nhập.')
        if host == 'ctsv.hcmus.edu.vn' and re.fullmatch(r'/news/[\w-]+/?', parsed.path):
            slug = parsed.path.strip('/').split('/')[-1]
            raw, resolved, mime = self.get('https://ctsv.hcmus.edu.vn/api/news/' + quote(slug))
            data = json.loads(raw)
            data = data.get('data', data)
            if not isinstance(data, dict) or data.get('slug') != slug or not isinstance(data.get('content'), str):
                raise FetchError('Chưa xác minh được đúng bài đăng và toàn văn của nguồn.')
            parser = ArticleText(plain=True)
            parser.feed(data['content'])
            text = (str(data.get('title') or '').strip() + '\n\n' + parser.text()).strip()
            if not parser.text() or (parser.images and len(parser.text()) < 120):
                raise FetchError('Thông tin nằm trong ảnh hoặc thiếu văn bản. Hãy dán nội dung tương ứng.')
            return {'text': text, 'resolved_url': url, 'complete': True, 'correct_post': True, 'media_text_required': False}
        raw, resolved, mime = self.get(url)
        if 'text/html' not in mime:
            raise FetchError('Bộ đọc cần bài viết dạng văn bản; chưa đọc ảnh, video hoặc tệp đính kèm.')
        calendar_text = hcmus_calendar_entry(raw, resolved)
        if calendar_text:
            return {'text': calendar_text, 'resolved_url': resolved, 'complete': True,
                    'correct_post': True, 'media_text_required': False}
        parser = ArticleText()
        parser.feed(raw)
        body = parser.text()
        if parser.containers != 1 or not parser.closed or len(body) < 80 or re.search(r'đăng nhập để|log in to|sign in to|captcha', body, re.I):
            raise FetchError('Chưa lấy được toàn văn của đúng một bài đăng. Bạn có thể dán nội dung để tiếp tục.')
        if parser.images and len(body) < 120 or re.search(r'(?:xem thêm|read more)\s*$', body, re.I):
            raise FetchError('Caption chưa đầy đủ hoặc thông tin nằm trong ảnh. Hãy dán toàn văn.')
        text = (parser.title().strip() + '\n\n' + body).strip()
        return {'text': text, 'resolved_url': resolved, 'complete': True, 'correct_post': True, 'media_text_required': False}


class ArticleText(HTMLParser):
    BLOCKS = {'p', 'div', 'br', 'li', 'h1', 'h2', 'h3', 'tr', 'section'}
    def __init__(self, plain=False):
        super().__init__(convert_charrefs=True)
        self.parts, self.headings = [], []
        self.stack = []
        self.depth = 0
        self.active = plain
        self.plain = plain
        self.root_depth = 0
        self.ignore = 0
        self.h1 = 0
        self.containers = 1 if plain else 0
        self.closed = plain
        self.images = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        void = tag in ('br', 'hr', 'img', 'input', 'meta', 'link', 'source', 'wbr')
        if not void:
            self.depth += 1
        if tag in ('script', 'style', 'nav', 'aside', 'form'):
            self.ignore += 1
        classes = set(attrs.get('class', '').split())
        if not self.plain and ('entry-content' in classes or attrs.get('itemprop') == 'articleBody') and not self.active:
            self.active = True
            self.root_depth = self.depth
            self.containers += 1
        if tag == 'h1' and not self.ignore:
            self.h1 += 1
        if self.active and tag == 'img':
            self.images += 1
        if self.active and tag in self.BLOCKS:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if self.active and tag in self.BLOCKS:
            self.parts.append('\n')
        if self.active and not self.plain and self.depth == self.root_depth:
            self.active = False
            self.closed = True
        if tag == 'h1':
            self.h1 = max(0, self.h1 - 1)
        if tag in ('script', 'style', 'nav', 'aside', 'form'):
            self.ignore = max(0, self.ignore - 1)
        self.depth = max(0, self.depth - 1)

    def handle_data(self, data):
        if not self.ignore:
            if self.active:
                self.parts.append(data)
            if self.h1:
                self.headings.append(data)

    def text(self):
        return '\n'.join(' '.join(line.split()) for line in ''.join(self.parts).splitlines() if line.strip())

    def title(self):
        return ' '.join(self.headings)


def hcmus_calendar_entry(html, url):
    """Read a public calendar entry with an exact Event URL on the HCMUS site."""
    target = urlsplit(url)
    if target.scheme != 'https' or target.netloc != 'hcmus.edu.vn' or not re.fullmatch(r'/event/[\w-]+/?', target.path):
        return None
    entries = []
    for block in re.findall(r'<script\b[^>]*\btype=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, re.I | re.S):
        try:
            value = json.loads(block)
        except (ValueError, RecursionError):
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict) and item.get('@type') == 'Event' and item.get('url') == url:
                entries.append(item)
    if len(entries) != 1:
        return None
    event = entries[0]
    name = event.get('name')
    start, end = event.get('startDate'), event.get('endDate')
    if event.get('eventStatus') not in (None, 'https://schema.org/EventScheduled'):
        return None  # Read the article for cancellation or rescheduling details.
    if not isinstance(name, str) or not name.strip() or not all(isinstance(t, str) for t in (start, end)):
        return None
    description = event.get('description') or ''
    parser = ArticleText(plain=True)
    parser.feed(description if isinstance(description, str) else '')
    lines = [unescape(name).strip(), parser.text(), 'Lịch sự kiện do HCMUS công bố:',
             'Bắt đầu: ' + start, 'Kết thúc: ' + end]
    venue = event.get('location')
    if isinstance(venue, dict) and isinstance(venue.get('name'), str) and venue['name'].strip():
        lines.append('Địa điểm: ' + unescape(venue['name']))
    return '\n'.join(line for line in lines if line)


def acquire_post(url, *, reader=None):
    deadline = time.monotonic() + TIMEOUT
    source_url_or_none(url)
    # A supplied test/production browser adapter still receives a guarded URL.
    public_target(url)
    adapter = reader or PublicPostReader(deadline)
    try:
        value = adapter.read_post(url)
        if not value.get('complete') or not value.get('correct_post') or value.get('media_text_required'):
            raise FetchError('Chưa lấy đủ nội dung bài đăng. Hãy dán toàn văn.')
        raw = value.get('text')
        if not isinstance(raw, str) or not raw.strip():
            raise FetchError('Bài đăng không có văn bản để đọc.')
        resolved = value.get('resolved_url') or url
        if time.monotonic() >= deadline:
            raise FetchError('Đọc nguồn quá thời gian chờ.')
        public_target(resolved, deadline - time.monotonic())
        return {'text': raw, 'input_url': url, 'resolved_url': resolved,
                'fetched_at': datetime.now(timezone.utc).isoformat(), 'completeness': 'COMPLETE',
                'sha256': hashlib.sha256(raw.encode()).hexdigest()}
    except (OSError, ValueError, TypeError, KeyError, UnicodeError) as exc:
        raise FetchError('Không đọc được toàn văn nguồn. Bạn có thể thử lại hoặc dán nội dung.') from exc
