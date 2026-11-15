#!/usr/bin/env bash
# Rebuild the golden snapshot: restore base, apply scenarios/seed.sql, dump.
# Fast (seconds); the slow Synthea import is only needed to rebuild base.
set -euo pipefail
cd "$(dirname "$0")/.."
scripts/restore.sh base
docker exec -i chartwalker-mysql-1 mariadb -uroot -proot openemr < scenarios/seed.sql
scripts/snapshot.sh golden
