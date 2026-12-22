#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
cd "$here"
py="$here/.venv/bin/python"
if [[ ! -x "$py" ]]; then
  python3 -m venv "$here/.venv"
fi
if ! "$py" -B - <<'PY'
from importlib.metadata import version, PackageNotFoundError
from pathlib import Path
for line in Path("requirements.txt").read_text().splitlines():
    name, pin = line.split("==")
    try:
        if version(name) != pin:
            raise SystemExit(1)
    except PackageNotFoundError:
        raise SystemExit(1)
PY
then
  "$py" -m pip install -r requirements.txt
fi
cd "$here/.."
if [[ "${1-}" == "--setup-only" ]]; then exit 0; fi
exec "$py" -B -m moata30.run "$@"
