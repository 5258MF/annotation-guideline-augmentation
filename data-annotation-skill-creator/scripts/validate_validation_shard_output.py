"""Read-only self-check for one Validation annotation-runner shard."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.annotation_common import configure_utf8_stdio
from scripts.validation_sharding import validate_shard_output


def main() -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--shard", required=True)
    args = parser.parse_args()
    report = validate_shard_output(args.workspace, args.shard)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("valid") else 1


if __name__ == "__main__":
    raise SystemExit(main())
