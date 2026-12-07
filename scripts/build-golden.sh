#!/usr/bin/env bash
# Rebuild the golden snapshot: restore base, apply scenarios/seed.sql, dump.
# Fast (seconds); the slow Synthea import is only needed to rebuild base.
set -euo pipefail
cd "$(dirname "$0")/.."
scripts/restore.sh base
db=${CHARTWALKER_MYSQL_CONTAINER:-chartwalker-mysql-1}
db_user=${CHARTWALKER_DB_USER:-root}
db_pass=${CHARTWALKER_DB_PASS:-root}
db_name=${CHARTWALKER_DB_NAME:-openemr}
docker exec -i "$db" mariadb "-u$db_user" "-p$db_pass" "$db_name" < scenarios/seed.sql
scripts/snapshot.sh golden
