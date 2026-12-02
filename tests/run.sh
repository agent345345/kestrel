#!/usr/bin/env bash
# One-command test run. Set KESTREL_ENGINE to use a specific binary.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .tmp
python3 -m unittest discover -s tests -p 'test_*.py' -v
