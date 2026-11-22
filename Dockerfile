FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/db \
    PUID=1000 \
    PGID=1000 \
    TZ=Europe/London

# tzdata so TZ gives the club's local time ("today", "on the range now").
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY app/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY rootfs/ /
COPY app/ /app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=4)" || exit 1

# Starts as root only to fix /db ownership, then drops to PUID:PGID.
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["gunicorn", "--preload", "--no-control-socket", "--workers", "2", "--bind", "0.0.0.0:8000", "--access-logfile", "-", "app:app"]
