FROM python:3.13-alpine
# su-exec drops root after the entrypoint fixes ownership of the data volume.
RUN apk add --no-cache su-exec && mkdir -p /data && chown 1000:1000 /data
WORKDIR /app
COPY app/ /app/
COPY deploy/entrypoint.sh /entrypoint.sh
RUN chmod 0755 /entrypoint.sh
ENV DB_PATH=/data/xmas.db \
    PORT=8025 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
VOLUME /data
EXPOSE 8025
HEALTHCHECK --interval=60s --timeout=5s \
  CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}{os.environ.get(\"BASE_PATH\",\"\").rstrip(\"/\")}/api/health')"
ENTRYPOINT ["/entrypoint.sh"]
