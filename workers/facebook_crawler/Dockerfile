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

# Man hinh ao, VNC de dang nhap tay, phong chu co dau tieng Viet
RUN apt-get update \
    && apt-get install -y --no-install-recommends xvfb xauth x11vnc fonts-noto-core tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
# Chromium cai cung phien ban voi goi playwright vua cai (--with-deps cai thu vien he thong)
RUN pip install -r requirements.txt \
    && python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 crawler \
    && mkdir -p /app/fb_profile /app/output \
    && chown -R crawler:crawler /app

COPY --chown=crawler:crawler *.py pages.txt ./
COPY --chown=crawler:crawler deploy/*.sh ./deploy/
RUN chmod +x deploy/*.sh

# Entrypoint chay bang root chi de sua quyen thu muc gan vao, roi chuyen sang user crawler
ENTRYPOINT ["/app/deploy/docker_entrypoint.sh"]
CMD ["crawl"]
