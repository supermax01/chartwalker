#!/usr/bin/env bash
# Generate the synthetic patient cohort as C-CDA files with Synthea.
# Deterministic: fixed seed, clinician seed and reference date. Synthea runs in a
# container with no network. Output: cache/synthea/output/ccda/*.xml
set -euo pipefail
cd "$(dirname "$0")/.."
source config/sandbox.env

jar=cache/synthea/synthea-with-dependencies.jar
mkdir -p cache/synthea
if [[ ! -f $jar ]]; then
  echo "Downloading Synthea jar"
  curl -fsSL -o "$jar.part" "$SYNTHEA_URL"
  mv "$jar.part" "$jar"
fi
echo "$SYNTHEA_SHA256  $jar" | shasum -a 256 -c - >/dev/null \
  || { echo "FAIL: Synthea jar hash mismatch (upstream rolling build changed?)" >&2; exit 1; }

rm -rf cache/synthea/output
docker run --rm --network none \
  -v "$PWD/cache/synthea:/work" -w /work \
  --user "$(id -u):$(id -g)" \
  "$JRE_IMAGE" \
  java -jar synthea-with-dependencies.jar \
    -s "$SYNTHEA_SEED" -cs "$SYNTHEA_SEED" -r "$SYNTHEA_REFERENCE_DATE" \
    -p "$SYNTHEA_POPULATION" \
    --exporter.fhir.export false --exporter.ccda.export true \
    --exporter.hospital.fhir.export false --exporter.practitioner.fhir.export false \
    --generate.only_alive_patients true \
    "$SYNTHEA_STATE"

n=$(ls cache/synthea/output/ccda/*.xml | wc -l | tr -d ' ')
echo "Generated $n C-CDA files"
[[ $n -gt 0 ]] || { echo "FAIL: no C-CDA output" >&2; exit 1; }
