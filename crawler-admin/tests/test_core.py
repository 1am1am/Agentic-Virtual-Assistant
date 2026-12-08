import json
import os
import sys
import tempfile
import time

sys.path.insert(0, sys.argv[1])
from core.config_store import ConfigStore, GlobalSettings, SourceIn
from core.jobs import AlreadyRunning, JobManager
from core.scheduler import Scheduler

d = tempfile.mkdtemp()
os.chdir(d)
os.environ["FB_PAGE_ACCESS_TOKEN"] = "fake"

pages = {
    "https://ex.com/robots.txt": b"User-agent: *\nDisallow: /private\n",
    "https://ex.com/": b"<html><title>Home</title><script>x=1</script><p>Xin chao</p><a href='/a'>a</a><a href='/private/x'>p</a><a href='https://other.com/'>o</a></html>",
    "https://ex.com/a": b"<title>A</title><p>Trang A</p>",
}
calls = []


def fetch(url, headers):
    calls.append(url)
    if "graph.facebook.com" in url:
        if "after=2" in url:
            return json.dumps({"data": [{"id": "3", "message": "c"}]}).encode()
        return json.dumps(
            {
                "data": [{"id": "1", "message": "a"}, {"id": "2", "message": "b"}],
                "paging": {"next": "https://graph.facebook.com/v21.0/x/posts?after=2"},
            }
        ).encode()
    if url in pages:
        return pages[url]
    raise OSError("404 " + url)


store = ConfigStore("cfg.json")
store.update_settings(GlobalSettings(request_delay_sec=0.2))
web = store.add_source(
    SourceIn(name="Web", type="web", target="https://ex.com/", follow_links=True, max_items=10)
)
fb = store.add_source(
    SourceIn(
        name="FB", type="facebook_graph_page", target="1234", max_items=10, schedule_minutes=60
    )
)
manual = store.add_source(
    SourceIn(name="Manual", type="web", target="https://ex.com/a", schedule_minutes=0)
)
jm = JobManager(store, "jobs.db", fetch=fetch)


def wait():
    for _ in range(100):
        if not any(jm.is_running(s.id) for s in store.load().sources):
            return
        time.sleep(0.05)


# 1. Cào ngay nguồn schedule=0 (chỉ tay) -> vẫn chạy
j = jm.run_now(manual.id)
wait()
job = [x for x in jm.list_jobs() if x["id"] == j][0]
assert job["status"] == "success" and job["items"] == 1 and job["trigger"] == "manual", job

# 2. Web crawl: robots.txt chặn /private, không đi ra domain khác, bỏ script
j = jm.run_now(web.id)
try:
    jm.run_now(web.id)
    raise AssertionError("phải chặn chạy trùng")
except AlreadyRunning:
    pass
wait()
job = [x for x in jm.list_jobs() if x["id"] == j][0]
with open(job["output_file"], encoding="utf-8") as fh:
    lines = [json.loads(row) for row in fh]
urls = [row["url"] for row in lines]
assert urls == ["https://ex.com/", "https://ex.com/a"], urls
assert not any("private" in c or "other.com" in c for c in calls)
assert "x=1" not in lines[0]["text"] and lines[0]["title"] == "Home"

# 3. Graph API phân trang
j = jm.run_now(fb.id)
wait()
job = [x for x in jm.list_jobs() if x["id"] == j][0]
assert job["status"] == "success" and job["items"] == 3, job

# 4. Scheduler: chỉ chạy nguồn có lịch; FB vừa chạy tay -> chưa có lần 'schedule' nên tới hạn ngay
sch = Scheduler(store, jm)
started = sch.tick()
wait()
names = {x["source_name"] for x in jm.list_jobs() if x["id"] in started}
assert names == {"FB"}, names
assert sch.tick() == [], "vừa chạy theo lịch, chưa tới hạn"
assert sch.next_run(manual.id) is None

# 5. Tắt scheduler -> không chạy gì
s = store.load().settings
s.scheduler_enabled = False
store.update_settings(s)
assert sch.tick() == []

# 6. Thiếu token -> job failed có thông báo
del os.environ["FB_PAGE_ACCESS_TOKEN"]
j = jm.run_now(fb.id)
wait()
job = [x for x in jm.list_jobs() if x["id"] == j][0]
assert job["status"] == "failed" and "FB_PAGE_ACCESS_TOKEN" in job["error"], job

# 7. run_all_now chỉ chạy nguồn đang bật
store.update_source(web.id, SourceIn(**{**web.model_dump(exclude={"id"}), "enabled": False}))
r = jm.run_all_now()
wait()
assert len(r["job_ids"]) == 2, r
jm.shutdown()
print("ALL OK")
