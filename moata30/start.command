#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
for arg in "$@"; do
    case "$arg" in
        --inputs-only|-h|--help) exec python3 -B experiment.py "$@" ;;
    esac
done
if [[ ! -x .venv/bin/python ]]; then
    python3 -m venv .venv
fi
source .venv/bin/activate
if ! cmp -s requirements.txt .venv/installed.txt || ! command -v sumo >/dev/null; then
    python -m pip install --upgrade pip
    python -m pip install -r requirements.txt
    cp requirements.txt .venv/installed.txt
fi
if [[ "${1:-}" == "--curb-check" ]]; then
    exec python -B curb_check.py
fi
exec python -u -B experiment.py "$@"
