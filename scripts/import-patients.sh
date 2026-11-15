#!/usr/bin/env bash
# Import the generated C-CDA cohort into the running OpenEMR container.
# Uses OpenEMR's own contrib/util/ccda_import/import_ccda.php in development
# mode (the only mode the script supports in 8.5, per its header).
# Refuses to run if the database already holds patients: reset first.
set -euo pipefail
cd "$(dirname "$0")/.."
source config/sandbox.env

oe=chartwalker-openemr-1
db=chartwalker-mysql-1
src=cache/synthea/output/ccda

n_files=$(ls "$src"/*.xml 2>/dev/null | wc -l | tr -d ' ')
[[ $n_files -gt 0 ]] || { echo "FAIL: no C-CDA files; run scripts/generate-patients.sh" >&2; exit 1; }

existing=$(docker exec "$db" mariadb -uroot -proot openemr -N -e "select count(*) from patient_data")
[[ $existing -eq 0 ]] || { echo "FAIL: patient_data already has $existing rows; run scripts/reset.sh --empty first" >&2; exit 1; }

docker exec "$oe" rm -rf /tmp/chartwalker-ccda
docker cp "$src" "$oe:/tmp/chartwalker-ccda"
docker exec "$oe" chown -R apache:apache /tmp/chartwalker-ccda

echo "Importing $n_files patients"
docker exec -e OPENEMR_ENABLE_CCDA_IMPORT=1 "$oe" su-exec apache php \
  /var/www/localhost/htdocs/openemr/contrib/util/ccda_import/import_ccda.php \
  --sourcePath=/tmp/chartwalker-ccda --site=default \
  --openemrPath=/var/www/localhost/htdocs/openemr --isDev=true
echo
docker exec "$oe" rm -rf /tmp/chartwalker-ccda

imported=$(docker exec "$db" mariadb -uroot -proot openemr -N -e "select count(*) from patient_data")
echo "patient_data rows: $imported (expected $n_files)"
[[ $imported -eq $n_files ]] || { echo "FAIL: import count mismatch" >&2; exit 1; }
