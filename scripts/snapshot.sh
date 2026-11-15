#!/usr/bin/env bash
# Dump the OpenEMR database to the golden snapshot (config: SNAPSHOT).
# Run once after a successful import; tasks restore from it.
set -euo pipefail
cd "$(dirname "$0")/.."
source config/sandbox.env
mkdir -p "$(dirname "$SNAPSHOT")"
docker exec chartwalker-mysql-1 mariadb-dump -uroot -proot \
  --single-transaction --routines --triggers --hex-blob --skip-dump-date openemr \
  | gzip -n > "$SNAPSHOT.part"
mv "$SNAPSHOT.part" "$SNAPSHOT"
shasum -a 256 "$SNAPSHOT" | tee "$SNAPSHOT.sha256"
ls -lh "$SNAPSHOT"
