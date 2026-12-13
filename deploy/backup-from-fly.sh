#!/bin/sh
# Pull a consistent copy of the live database from Fly.io to ./backups/ (needs flyctl, logged in).
set -eu
cd "$(dirname "$0")/.."
mkdir -p backups
out="backups/xmas-$(date +%Y%m%d-%H%M%S).db"
fly ssh console -C "python -c \"import sqlite3; s = sqlite3.connect('/data/xmas.db'); d = sqlite3.connect('/data/backup.db'); s.backup(d); d.close()\""
fly ssh sftp get /data/backup.db "$out"
echo "saved $out"
