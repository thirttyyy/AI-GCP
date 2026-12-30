#!/usr/bin/env bash
# An online SQLite snapshot, includes the model cache if enabled, excludes uploads and .env.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p backups
name="aigcp-$(date -u +%Y%m%dT%H%M%SZ)-$$.db"
# Write the backup in the container's temporary directory, outside the data volume.
docker compose exec -T app python - "$name" <<'PY'
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

target = Path("/tmp") / sys.argv[1]
with closing(sqlite3.connect("file:/app/data/aigcp.db?mode=ro", uri=True)) as src:
    with closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("SQLite integrity check failed")
PY
docker compose cp "app:/tmp/$name" "backups/$name"
docker compose exec -T app rm -- "/tmp/$name"
chmod 600 "backups/$name"
printf 'SQLite snapshot saved to backups/%s\n' "$name"
