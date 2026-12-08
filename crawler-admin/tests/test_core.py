"""Test core với mạng giả lập. Chạy: python3 tests/test_core.py [đường_dẫn_tới_crawler-admin]"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.config_store import ConfigStore, GlobalSettings, SourceIn  # noqa: E402
from core.jobs import AlreadyRunning, JobManager  # noqa: E402
from core.scheduler import Scheduler  # noqa: E402

PAGES = {
    "https://ex.com/robots.txt": b"User-agent: *\nDisallow: /private\n",
    "https://ex.com/": (
        b"<html><title>Home</title><script>x=1</script><p>Xin chao</p>"
        b"<a href='/a'>a</a><a href='/private/x'>p</a><a href='https://other.com/'>o</a></html>"
    ),
    "https://ex.com/a": b"<title>A</title><p>Trang A</p>",
}
GRAPH_PAGE_1 = {
    "data": [{"id": "1", "message": "a"}, {"id": "2", "message": "b"}],
    "paging": {"next": "https://graph.facebook.com/v21.0/x/posts?after=2"},
}
GRAPH_PAGE_2 = {"data": [{"id": "3", "message": "c"}]}


def main() -> None:
    os.chdir(tempfile.mkdtemp())
    os.environ["FB_PAGE_ACCESS_TOKEN"] = "fake"
    calls: list[str] = []

    def fetch(url: str, headers: dict) -> bytes:
        calls.append(url)
        if "graph.facebook.com" in url:
            return json.dumps(GRAPH_PAGE_2 if "after=2" in url else GRAPH_PAGE_1).encode()
        if url in PAGES:
            return PAGES[url]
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

    def wait() -> None:
        for _ in range(100):
            if not any(jm.is_running(s.id) for s in store.load().sources):
                return
            time.sleep(0.05)

    def job(job_id: int) -> dict:
        return next(x for x in jm.list_jobs() if x["id"] == job_id)

    # 1. Cào ngay nguồn schedule=0 (chỉ chạy tay) -> vẫn chạy
    j = jm.run_now(manual.id)
    wait()
    assert job(j)["status"] == "success", job(j)
    assert job(j)["items"] == 1 and job(j)["trigger"] == "manual", job(j)

    # 2. Web crawl: robots.txt chặn /private, không ra domain khác, bỏ <script>
    j = jm.run_now(web.id)
    try:
        jm.run_now(web.id)
    except AlreadyRunning:
        pass
    else:
        raise AssertionError("phải chặn chạy trùng")
    wait()
    with open(job(j)["output_file"], encoding="utf-8") as f:
        rows = [json.loads(line) for line in f]
    urls = [row["url"] for row in rows]
    assert urls == ["https://ex.com/", "https://ex.com/a"], urls
    assert not any("private" in c or "other.com" in c for c in calls)
    assert "x=1" not in rows[0]["text"] and rows[0]["title"] == "Home"

    # 3. Graph API phân trang
    j = jm.run_now(fb.id)
    wait()
    assert job(j)["status"] == "success" and job(j)["items"] == 3, job(j)

    # 4. Scheduler: chỉ chạy nguồn có lịch
    sch = Scheduler(store, jm)
    started = sch.tick()
    wait()
    names = {x["source_name"] for x in jm.list_jobs() if x["id"] in started}
    assert names == {"FB"}, names
    assert sch.tick() == [], "vừa chạy theo lịch, chưa tới hạn"
    assert sch.next_run(manual.id) is None

    # 5. Tắt scheduler -> không chạy gì
    settings = store.load().settings
    settings.scheduler_enabled = False
    store.update_settings(settings)
    assert sch.tick() == []

    # 6. Thiếu token -> job failed có thông báo
    del os.environ["FB_PAGE_ACCESS_TOKEN"]
    j = jm.run_now(fb.id)
    wait()
    assert job(j)["status"] == "failed" and "FB_PAGE_ACCESS_TOKEN" in job(j)["error"], job(j)

    # 7. run_all_now chỉ chạy nguồn đang bật
    store.update_source(web.id, SourceIn(**{**web.model_dump(exclude={"id"}), "enabled": False}))
    r = jm.run_all_now()
    wait()
    assert len(r["job_ids"]) == 2, r

    jm.shutdown()
    print("ALL OK")


if __name__ == "__main__":
    main()
