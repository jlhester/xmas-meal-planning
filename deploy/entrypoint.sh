#!/bin/sh
# Start the planner. Hosts like Fly.io mount the data volume owned by root, so when the container starts as
# root, give /data to the unprivileged app user (1000) and drop privileges. Started as non-root (for example
# `user: 1000:100` in Docker Compose), it just runs.
set -e
if [ "$(id -u)" = "0" ]; then
  mkdir -p /data
  chown -R 1000:1000 /data
  exec su-exec 1000:1000 python /app/server.py
fi
exec python /app/server.py
