"""Pack cache/synthea/output/ccda into data/cohort.tar.gz deterministically
(sorted names, fixed mtime/owner, no gzip timestamp), so the archive hash only
changes when the cohort does."""

import gzip
import io
import sys
import tarfile
from pathlib import Path

src = Path(sys.argv[1] if len(sys.argv) > 1 else "cache/synthea/output/ccda")
out = Path(sys.argv[2] if len(sys.argv) > 2 else "data/cohort.tar.gz")
MTIME = 1793491200  # 2026-11-01T00:00:00Z

buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
    for path in sorted(src.glob("*.xml")):
        info = tarfile.TarInfo(f"ccda/{path.name}")
        data = path.read_bytes()
        info.size, info.mtime, info.mode = len(data), MTIME, 0o644
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        tar.addfile(info, io.BytesIO(data))
out.parent.mkdir(parents=True, exist_ok=True)
with open(out, "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", mtime=0, filename="") as gz:
    gz.write(buf.getvalue())
print(f"{out}: {out.stat().st_size / 1e6:.1f} MB, {len(list(src.glob('*.xml')))} patients")
