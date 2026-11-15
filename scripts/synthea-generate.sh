#!/usr/bin/env bash
# Generate seeded synthetic patients as C-CDA files.
# Synthea runs in a throwaway container with no network; only cache/synthea is mounted.
set -euo pipefail
cd "$(dirname "$0")/.."
source config/sandbox.env

jar=cache/synthea/synthea-with-dependencies.jar
mkdir -p cache/synthea
if [[ ! -f "$jar" ]]; then
  echo "Downloading Synthea jar"
  curl -fsSL -o "$jar" "$SYNTHEA_URL"
fi
echo "$SYNTHEA_SHA256  $jar" | shasum -a 256 -c - >/dev/null || {
  echo "FAIL: Synthea jar hash mismatch (upstream publishes a rolling build)." >&2
  echo "Inspect the new jar, then update SYNTHEA_SHA256 in config/sandbox.env." >&2
  exit 1
}

# Fresh output folder inside the mounted cache; remove only generated files.
docker run --rm --network none -v "$PWD/cache/synthea:/work" -w /work "$JRE_IMAGE" \
  sh -c 'rm -rf /work/output && java -jar synthea-with-dependencies.jar \
    -s "$0" -cs "$0" -r 20261114 -p "$1" \
    --exporter.fhir.export false --exporter.ccda.export true \
    --exporter.hospital.fhir.export false --exporter.practitioner.fhir.export false \
    --generate.only_alive_patients true "$2" | tail -3' \
  "$SYNTHEA_SEED" "$SYNTHEA_POPULATION" "$SYNTHEA_STATE"

count=$(find cache/synthea/output/ccda -name '*.xml' | wc -l | tr -d ' ')
echo "C-CDA files: $count"
[[ "$count" -ge 1 ]]
