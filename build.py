"""Build a reproducible, single-file external adapter with Pullgate's pinned helpers."""

import argparse
import io
from pathlib import Path
import subprocess
import zipfile

PULLGATE_COMMIT = "8f39f1ab086a99dda02d910c52baef84810574ca"
root = Path(__file__).resolve().parent
parser = argparse.ArgumentParser()
parser.add_argument("pullgate", type=Path)
parser.add_argument("--python", default="/opt/dblift/bin/python")
args = parser.parse_args()
if not Path(args.python).is_absolute() or any(c.isspace() for c in args.python):
    parser.error("--python must be an absolute interpreter path without whitespace")
sources = {"__main__.py": (root / "src" / "__main__.py").read_bytes()}
for archive_name, source_path in {
    "kit.py": "contrib/recipes/migrate/adapters/kit.py",
    "sqlwarn.py": "contrib/recipes/lib/sqlwarn.py",
    "PULLGATE-LICENSE": "LICENSE",
}.items():
    sources[archive_name] = subprocess.check_output(
        ["git", "-C", args.pullgate, "show", f"{PULLGATE_COMMIT}:{source_path}"]
    )
archive_buffer = io.BytesIO()
archive_buffer.write(f"#!{args.python} -I\n".encode())
with zipfile.ZipFile(archive_buffer, "w") as archive:
    for name in sorted(sources):
        archive.writestr(zipfile.ZipInfo(name), sources[name])
target = root / "pullgate-dblift"
target.write_bytes(archive_buffer.getvalue())
target.chmod(0o755)
