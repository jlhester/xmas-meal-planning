#!/bin/sh
# Make a consistent copy of a running planner's SQLite DB as app/initial.db, so the next deploy to a fresh
# volume starts with this data instead of seed.json. Usage: deploy/snapshot-db.sh /path/to/xmas.db
set -eu
src="${1:?usage: deploy/snapshot-db.sh /path/to/xmas.db}"
dest="$(dirname "$0")/../app/initial.db"
python3 -c 'import sqlite3, sys; s = sqlite3.connect(sys.argv[1]); d = sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()' "$src" "$dest"
python3 -c 'import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); print("snapshot:", c.execute("select count(*) from items").fetchone()[0], "dishes ->", sys.argv[1])' "$dest"
