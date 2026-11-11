"""Local lexical retrieval with source-page provenance; no generated answers."""
import json
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path

INDEX = Path(__file__).resolve().parent / 'data' / 'knowledge.local.json'


def tokens(text):
    folded = unicodedata.normalize('NFKD', text.lower()).replace('đ', 'd')
    folded = ''.join(c for c in folded if not unicodedata.combining(c))
    return re.findall(r'[a-z0-9]+', folded)


def search(query):
    if not isinstance(query, str) or len(query) > 300:
        raise ValueError('Từ khóa phải là chuỗi tối đa 300 ký tự.')
    terms = set(tokens(query))
    if not terms:
        return {'results': [], 'method': 'lexical_tfidf', 'notice': 'Nhập từ khóa để tìm đoạn tài liệu gốc.'}
    if not INDEX.is_file():
        return {'results': [], 'method': 'lexical_tfidf', 'notice': 'Chưa tạo chỉ mục tài liệu cục bộ. Xem README.'}
    records = json.loads(INDEX.read_text(encoding='utf-8'))
    documents = [Counter(tokens(r['title'] + ' ' + r['excerpt'])) for r in records]
    ranked = []
    for record, counts in zip(records, documents):
        score = sum((1 + math.log(counts[t])) * (1 + math.log((len(records) + 1) /
                    (1 + sum(t in d for d in documents)))) for t in terms if t in counts)
        if score:
            ranked.append({**record, 'score': round(score, 4)})
    ranked.sort(key=lambda r: (-r['score'], r['id']))
    return {'results': ranked[:5], 'method': 'lexical_tfidf',
            'notice': 'Đoạn trích tài liệu học phần, không phải quy định hoặc thông báo hoạt động hiện hành.'}
