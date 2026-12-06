# Crawler Facebook cua CampusQuest trong mot container: Python + Chromium + man hinh ao (Xvfb).
# Chromium chay CO CUA SO tren man hinh ao, khong dung headless (headless bi Facebook dang xuat phien).
# Dung: xem README, muc "Chay bang Docker". Build tu thu muc workers/facebook_crawler/.
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    TZ=Asia/Ho_Chi_Minh \
    VENV=/usr/local \
    VNC_LOCALHOST_ONLY=0

# Man hinh ao, VNC de dang nhap tay, phong chu co dau tieng Viet.
# libatomic1: Node di kem playwright can no (thieu thi bao "libatomic.so.1", nhat la tren ARM/Mac M).
RUN apt-get update \
    && apt-get install -y --no-install-recommends xvfb xauth x11vnc fonts-noto-core tzdata libatomic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
# Thu vien he thong ma Chromium can, roi Chromium dung phien ban voi goi playwright vua cai.
# Tach rieng tung buoc: build loi thi biet ngay buoc nao, va cac buoc da xong duoc giu cache.
RUN python -m playwright install-deps chromium && rm -rf /var/lib/apt/lists/*
RUN python -m playwright install chromium

RUN useradd --create-home --uid 1000 crawler \
    && mkdir -p /app/fb_profile /app/output \
    && chown -R crawler:crawler /app

COPY --chown=crawler:crawler *.py pages.txt ./
COPY --chown=crawler:crawler deploy/*.sh ./deploy/
RUN chmod +x deploy/*.sh \
    && mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix  # man hinh ao chay bang user thuong

# Moi lan chay container la hostname moi: xoa khoa Chromium sot lai (xem deploy/run_daily.sh)
ENV CLEAR_STALE_PROFILE_LOCK=1

# Entrypoint chay bang root chi de sua quyen thu muc gan vao, roi chuyen sang user crawler
ENTRYPOINT ["/app/deploy/docker_entrypoint.sh"]
CMD ["crawl"]
