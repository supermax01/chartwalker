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
docker exec chartwalker-mysql-1 mariadb-dump -uroot -proot \
  --single-transaction --routines --triggers --hex-blob --skip-dump-date openemr \
  | gzip -n > "$out.part"
mv "$out.part" "$out"
(cd "$SNAPSHOT_DIR" && shasum -a 256 "$name.sql.gz" | tee "$name.sql.gz.sha256")
