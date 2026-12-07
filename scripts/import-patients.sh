#!/usr/bin/env bash
# Import the shipped synthetic cohort (data/cohort.tar.gz, 50 Synthea patients as
# C-CDA) into the running OpenEMR container, using OpenEMR's own
# contrib/util/ccda_import/import_ccda.php in development mode (the only mode the
# script supports in 8.5, per its header). Refuses to run if the database already
# holds patients.
set -euo pipefail
cd "$(dirname "$0")/.."
source config/sandbox.env

oe=${CHARTWALKER_OPENEMR_CONTAINER:-chartwalker-openemr-1}
db=${CHARTWALKER_MYSQL_CONTAINER:-chartwalker-mysql-1}
db_user=${CHARTWALKER_DB_USER:-root}
db_pass=${CHARTWALKER_DB_PASS:-root}
db_name=${CHARTWALKER_DB_NAME:-openemr}

echo "$COHORT_SHA256  data/cohort.tar.gz" | shasum -a 256 -c - >/dev/null \
  || { echo "FAIL: data/cohort.tar.gz does not match COHORT_SHA256" >&2; exit 1; }
rm -rf cache/cohort && mkdir -p cache/cohort
tar -xzf data/cohort.tar.gz -C cache/cohort
src=cache/cohort/ccda
n_files=$(ls "$src"/*.xml | wc -l | tr -d ' ')

existing=$(docker exec "$db" mariadb "-u$db_user" "-p$db_pass" "$db_name" -N -e "select count(*) from patient_data")
[[ $existing -eq 0 ]] || { echo "FAIL: patient_data already has $existing rows; start from a fresh install (make clean-sandbox && make sandbox)" >&2; exit 1; }

docker exec "$oe" rm -rf /tmp/chartwalker-ccda
docker cp "$src" "$oe:/tmp/chartwalker-ccda"
docker exec "$oe" chown -R apache:apache /tmp/chartwalker-ccda

echo "Importing $n_files patients (about 6 s each)"
docker exec -e OPENEMR_ENABLE_CCDA_IMPORT=1 "$oe" su-exec apache php \
  /var/www/localhost/htdocs/openemr/contrib/util/ccda_import/import_ccda.php \
  --sourcePath=/tmp/chartwalker-ccda --site=default \
  --openemrPath=/var/www/localhost/htdocs/openemr --isDev=true >/dev/null
docker exec "$oe" rm -rf /tmp/chartwalker-ccda

imported=$(docker exec "$db" mariadb "-u$db_user" "-p$db_pass" "$db_name" -N -e "select count(*) from patient_data")
echo "patient_data rows: $imported (expected $n_files)"
[[ $imported -eq $n_files ]] || { echo "FAIL: import count mismatch" >&2; exit 1; }
