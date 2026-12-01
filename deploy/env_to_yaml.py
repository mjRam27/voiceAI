"""Turn a .env file into a Cloud Run --env-vars-file (YAML), with overrides.

    python deploy/env_to_yaml.py .env deploy/.cloudrun.env.yaml --set HEADLESS=true --drop WEB_PORT

Empty values are skipped. The output contains secrets: it's git- and gcloud-ignored.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and value:
            values[key] = value
    return values


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    src, dst, rest = Path(argv[0]), Path(argv[1]), argv[2:]
    values = parse_env(src)
    mode = None
    for arg in rest:
        if arg in ("--set", "--drop"):
            mode = arg
        elif mode == "--set" and "=" in arg:
            k, v = arg.split("=", 1)
            values[k] = v
        elif mode == "--drop":
            values.pop(arg, None)
    # JSON-quoted scalars are valid YAML and survive any special characters in secrets.
    dst.write_text("".join(f"{k}: {json.dumps(v)}\n" for k, v in sorted(values.items())), encoding="utf-8")
    print(f"wrote {len(values)} variables to {dst} (names: {', '.join(sorted(values))})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
