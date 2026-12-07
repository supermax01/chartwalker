#!/usr/bin/env bash
# Dump the OpenEMR database to snapshots/<name>.sql.gz (default: golden).
#   base   = the raw Synthea import (slow to rebuild: ~5.5 min)
#   golden = base + scenarios/seed.sql (what every task starts from)
set -euo pipefail
cd "$(dirname "$0")/.."
source config/sandbox.env
name=${1:-golden}
out="$SNAPSHOT_DIR/$name.sql.gz"
mkdir -p "$SNAPSHOT_DIR"
db=${CHARTWALKER_MYSQL_CONTAINER:-chartwalker-mysql-1}
db_user=${CHARTWALKER_DB_USER:-root}
db_pass=${CHARTWALKER_DB_PASS:-root}
db_name=${CHARTWALKER_DB_NAME:-openemr}
docker exec "$db" mariadb-dump "-u$db_user" "-p$db_pass" \
  --single-transaction --routines --triggers --hex-blob --skip-dump-date "$db_name" \
  | gzip -n > "$out.part"
mv "$out.part" "$out"
(cd "$SNAPSHOT_DIR" && shasum -a 256 "$name.sql.gz" | tee "$name.sql.gz.sha256")
