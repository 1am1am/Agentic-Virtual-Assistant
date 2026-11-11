"""CampusQuest discovery feed: public university sources, exact source excerpts.

This is separate from Frame 5's single-post import. Fetching the feed never
runs extraction, infers awarded points, or marks a student as registered.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
from pathlib import Path
import re
import threading
import time
import unicodedata
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

from source_reader import PublicPostReader, ArticleText
from participation import quiz_or_survey

CACHE = Path(__file__).resolve().parent / 'data' / 'activities.local.json'
SOURCES = [
 {'id':'ctsv','name':'Phòng Công tác Sinh viên','short':'CT','url':'https://ctsv.hcmus.edu.vn/','endpoint':'https://ctsv.hcmus.edu.vn/api/news/latest?limit=40','adapter':'ctsv'},
 {'id':'doanhoi','name':'Đoàn – Hội HCMUS','short':'ĐH','url':'https://doantn.hcmus.edu.vn/','endpoint':'https://doantn.hcmus.edu.vn/feed/','adapter':'rss'},
 {'id':'hcmus','name':'Sự kiện HCMUS','short':'US','url':'https://hcmus.edu.vn/','endpoint':'https://hcmus.edu.vn/wp-json/tribe/events/v1/events','adapter':'events'},
]
_LOCK=threading.Lock()
_LAST_REFRESH=0


def plain(html):
    parser=ArticleText(plain=True)
    parser.feed(str(html or ''))
    return parser.text()


def relevant(title):
    title=unicodedata.normalize('NFC',title)
    if re.search(r'recap|tổng kết|kết quả|danh sách.*đã tham gia',title,re.I):return False
    return bool(quiz_or_survey(title, '') or re.search(r'workshop|seminar|talkshow|chuyên đề|tập huấn|hội thảo|hội nghị|cuộc thi|ngày hội|hiến máu|tình nguyện|chiến dịch|giao lưu|sinh hoạt|cộng đồng|uprace|hoạt động|bookathon',title,re.I))


def source_time(body):
    """Copy the labeled event-time line, never a publication/registration date."""
    lines=body.splitlines()
    for index,line in enumerate(lines):
        normalized=unicodedata.normalize('NFC',line)
        match=re.match(r'^\s*(?:[-–•]|\d+[.)])?\s*thời gian(?:\s+(?:tổ chức|diễn ra))?\s*[:：]\s*(.*)',normalized,re.I)
        if match:
            value=match.group(1).strip()
            if not value:
                value=next((entry.strip() for entry in lines[index+1:index+4] if entry.strip()),'')
            if re.search(r'\d|sẽ thông báo|chưa',value,re.I):
                return value[:240]
    return None


def feed_record(source, item_id, title, url, body, published, start=None, end=None, source_schedule=None, time_label=None):
    mention=next((line for line in body.splitlines() if re.search(r'điểm rèn luyện|\bĐRL\b',unicodedata.normalize('NFC',line),re.I)),None)
    academic=bool(re.search(r'seminar|workshop|talkshow|hội thảo|hội nghị|chuyên đề|tập huấn',unicodedata.normalize('NFC',title),re.I))
    text = title + '\n\n' + body
    if time_label:
        text += '\n\nThời gian: ' + time_label
    if source_schedule:
        text += '\n\n' + source_schedule
    return {'id':item_id,'title':title,'url':url,
        'source_id':source['id'],'source_name':source['name'],'source_short':source['short'],
        'published_at':published,'text':text,'excerpt':body[:260],
        'mentions_drl':bool(mention),'drl_evidence':mention[:500] if mention else None,
        'academic':academic,'start':start,'end':end,'source_time':time_label or source_time(body),
        'participation':quiz_or_survey(title, body)}


def _record(source,title,url,body,published=None,start=None,end=None,source_schedule=None):
    p=urlsplit(url)
    if p.scheme!='https' or p.hostname!=urlsplit(source['url']).hostname or p.username or p.password:
        raise ValueError('Article link must remain on its official source')
    title=plain(title)[:300];body=plain(body)
    if not title:raise ValueError('Missing title')
    return feed_record(source, hashlib.sha256(url.encode()).hexdigest()[:24], title, url, body, published,
                       start, end, source_schedule)


def parse_source(source,raw):
    records=[]
    if source['adapter']=='rss':
        if '<!DOCTYPE' in raw.upper() or '<!ENTITY' in raw.upper():raise ValueError('XML entities refused')
        root=ET.fromstring(raw)
        for item in root.findall('./channel/item')[:40]:
            title=item.findtext('title') or ''
            if not relevant(title):continue
            try:published=parsedate_to_datetime(item.findtext('pubDate')).astimezone(timezone.utc).isoformat()
            except (ValueError,TypeError,AttributeError):published=None
            body=item.findtext('{http://purl.org/rss/1.0/modules/content/}encoded') or item.findtext('description') or ''
            records.append(_record(source,title,item.findtext('link') or '',body,published))
    else:
        payload=json.loads(raw)
        entries=payload.get('data' if source['adapter']=='ctsv' else 'events')
        if not isinstance(entries,list):raise ValueError('Source schema changed')
        for item in entries[:40]:
            title=plain(item.get('title'))
            if not relevant(title):continue
            if source['adapter']=='ctsv':
                slug=item.get('slug')
                if not isinstance(slug,str) or not re.fullmatch(r'[\w-]+',slug):continue
                records.append(_record(source,title,source['url']+'news/'+slug,item.get('content') or item.get('summary'),item.get('createdAt')))
            else:
                def utc(key):
                    try:return datetime.strptime(item[key],'%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc).isoformat()
                    except (KeyError,ValueError,TypeError):return None
                schedule='Dữ liệu lịch sự kiện do nguồn công bố:\nBắt đầu: '+str(item.get('start_date') or 'Chưa rõ')+'\nKết thúc: '+str(item.get('end_date') or 'Chưa rõ')+'\nMúi giờ: '+str(item.get('timezone') or 'Chưa rõ')
                venue=item.get('venue')
                if isinstance(venue,dict) and venue.get('venue'):schedule+='\nĐịa điểm: '+plain(venue['venue'])
                records.append(_record(source,title,item.get('url') or '',item.get('description'),utc('date_utc'),utc('utc_start_date'),utc('utc_end_date'),schedule))
    return records


def snapshot():
    try:
        value=json.loads(CACHE.read_text(encoding='utf-8'))
        if not isinstance(value,dict) or not isinstance(value.get('items'),list):raise ValueError()
        return value
    except (OSError,ValueError):return {'items':[],'sources':[],'updated_at':None}


def refresh():
    global _LAST_REFRESH
    if not _LOCK.acquire(blocking=False):return {**snapshot(),'notice':'Đang có một yêu cầu cập nhật. Hiển thị bản tin đã lưu.'}
    try:
        if time.monotonic()-_LAST_REFRESH<60:return {**snapshot(),'notice':'Vừa cập nhật. Bạn có thể thử lại sau một phút.'}
        previous=snapshot();now=datetime.now(timezone.utc).isoformat();items=[];states=[]
        def read(source):
            try:
                raw,_,_=PublicPostReader().get(source['endpoint'])
                return source,parse_source(source,raw),None
            except Exception:return source,[],'Không đọc được nguồn trong lần cập nhật này.'
        with ThreadPoolExecutor(max_workers=3) as pool:
            for source,records,error in pool.map(read,SOURCES):
                if error:records=[item for item in previous['items'] if item.get('source_id')==source['id']]
                items.extend(records)
                states.append({'id':source['id'],'name':source['name'],'count':len(records),'status':'stale' if error and records else 'error' if error else 'synced','checked_at':now})
        unique={item['id']:item for item in items}
        result={'items':sorted(unique.values(),key=lambda item:item.get('published_at') or '',reverse=True),'sources':states,'updated_at':now}
        CACHE.parent.mkdir(parents=True,exist_ok=True)
        temp=CACHE.with_name('activities.tmp.local.json');temp.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');temp.replace(CACHE)
        _LAST_REFRESH=time.monotonic()
        return result
    finally:_LOCK.release()
