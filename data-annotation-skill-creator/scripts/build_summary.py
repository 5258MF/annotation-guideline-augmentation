"""Record functional facts for the final Creator release only."""
from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

try:
    from .annotation_common import dump_json
except ImportError:  # pragma: no cover
    from annotation_common import dump_json


SCHEMA = "creator-build-summary-v2"


def build_summary(zip_path: Path, *, entry_count: int | None = None, include_sha256: bool = False) -> dict[str, Any]:
    path = Path(zip_path)
    if not path.is_file(): raise FileNotFoundError(f"ZIP does not exist: {path}")
    with zipfile.ZipFile(path) as archive:
        count = len(archive.infolist())
    result = {"schema_version": SCHEMA, "entry_count": count if entry_count is None else entry_count, "size_bytes": path.stat().st_size}
    if include_sha256:
        result["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", dest="zip_path", type=Path, required=True); parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--include-sha256", action="store_true", help="optionally include a SHA-256 archive fingerprint")
    args = parser.parse_args()
    try: result = build_summary(args.zip_path, include_sha256=args.include_sha256); dump_json(args.output, result)
    except (OSError, ValueError, zipfile.BadZipFile) as exc: parser.exit(1, f"build summary failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__": main()
