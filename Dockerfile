# KickLiveRecorder — self-contained build image
# Source is fetched from GitHub at build time, so the build context only needs
# this repo. All versions are pinned here and in requirements.txt, and are raised by
# scripts/auto-update.py after testing. To try another version of upstream:
#   docker build --build-arg STREAMREC_REF=<tag-or-commit-sha> .
# Upstream: https://github.com/co-te/streamerREC (MIT)
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

LABEL org.opencontainers.image.title="KickLiveRecorder" \
      org.opencontainers.image.description="Self-hosted recorder for Kick live streams and chat" \
      org.opencontainers.image.source="https://github.com/zZupPan/KickLiveRecorder" \
      org.opencontainers.image.licenses="MIT"

# Debian packages are as new as this date; changing it fetches them again.
ARG APT_REFRESH=2026-12-23
RUN echo "$APT_REFRESH" && apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

# Fetch app source, pinned by commit (tags can move). chatrec and the patches below
# hook into upstream internals — re-test when bumping this.
# streamerREC release: 2.4
ARG STREAMREC_REF=4a7ccd55a45b1c98d24f383f50cfa1dffcc1e1fa
ADD https://github.com/co-te/streamerREC/archive/${STREAMREC_REF}.tar.gz /tmp/src.tgz
RUN tar -xzf /tmp/src.tgz -C /tmp \
    && mkdir -p /app \
    && cp -r /tmp/streamerREC-*/. /app/ \
    && rm -f /tmp/src.tgz

# Adapt upstream's UI and recorder. The scripts run in file name order, and each one
# fails the build if the upstream code it changes is no longer there.
COPY patches/ /tmp/patches/
RUN set -e; for p in /tmp/patches/*.py; do python "$p"; done; rm -rf /tmp/patches

# yt-dlp + curl_cffi (curl_cffi provides the TLS impersonation Kick requires;
# the standalone yt-dlp binary upstream uses does NOT bundle it).
# websockets: used by the integrated chat recorder (chatrec/).
# requirements.txt lists these and upstream's libraries with exact versions.
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/requirements.txt && pip check

# Integrated chat recorder (runs in the same process as streamerREC;
# entrypoint is chatrec.entry, which mounts it onto streamerREC's app).
COPY chatrec/ /app/chatrec/

RUN mkdir -p /recordings && \
    useradd --system --home-dir /app --shell /usr/sbin/nologin streamrec && \
    chown -R streamrec:streamrec /app /recordings && \
    rm -rf /tmp/streamerREC-*

WORKDIR /app

USER streamrec

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RECORDINGS_DIR=/recordings \
    STATIC_DIR=/app

HEALTHCHECK --interval=60s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -sf http://localhost:8080/api/health || exit 1

CMD ["uvicorn", "chatrec.entry:app", "--host", "0.0.0.0", "--port", "8080", "--limit-concurrency", "200", "--timeout-keep-alive", "10"]
