#!/usr/bin/env bash
# Mutation pilot: mutmut on src/lise/bibtex.py. Manual only, not a CI gate.
set -euo pipefail
export UV_CACHE_DIR="${UV_CACHE_DIR:-$PWD/.uv-cache}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."
uv run mutmut run
uv run mutmut results
