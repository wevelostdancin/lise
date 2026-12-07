#!/usr/bin/env bash
# Один цикл проверок локально и в CI: check | fast | fix | frontend.
# Job `check` в GitHub Actions вызывает этот скрипт (python+security часть),
# job `frontend` — режим frontend. Локальный `make check` гоняет всё сразу.
set -euo pipefail

export PIP_CACHE_DIR="${PIP_CACHE_DIR:-.pip-audit-cache}"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$PWD/.uv-cache}"
export npm_config_cache="${npm_config_cache:-$PWD/.npm-cache}"

cd "$(dirname "${BASH_SOURCE[0]}")/.."
mode="${1:-check}"
repo_root="$PWD"
frontend_dir="$repo_root/packages/lise-web/frontend"

MYPY_TARGETS=(
  src
  packages/lise-ontology/src
  packages/lise-lake/src
  packages/lise-swarm/src
  packages/lise-bio/src
  packages/lise-web/src
  packages/lise-agents/src
)
PYTEST_TARGETS=(
  tests/
  packages/lise-ontology/tests
  packages/lise-lake/tests
  packages/lise-swarm/tests
  packages/lise-bio/tests
  packages/lise-web/tests
  packages/lise-agents/tests
)

changed=()
while IFS= read -r file; do
  if [ -f "$file" ]; then changed+=("$file"); fi
done < <(git ls-files -co --exclude-standard 2>/dev/null || true)

run_step() {
  local step="$1"
  shift
  echo "== $step"
  "$@" || { echo "FAILED: $step" >&2; exit 1; }
}

tsc_step() { ( cd "$frontend_dir" && npx tsc --noEmit ); }
build_step() { ( cd "$frontend_dir" && npm run build ); }
e2e_mock() { ( cd "$frontend_dir" && LISE_E2E_MOCKS=1 npm run test:e2e -- --grep "(mock mode)" ); }
e2e_real() { ( cd "$frontend_dir" && npm run test:e2e -- --grep "golden path" ); }

frontend_steps() {
  if [ "${SKIP_FRONTEND:-0}" = "1" ]; then
    echo "== frontend (SKIPPED: SKIP_FRONTEND=1)"
    return 0
  fi
  if [ ! -d "$frontend_dir/node_modules" ]; then
    echo "FAILED: run npm ci in packages/lise-web/frontend first" >&2
    exit 1
  fi
  run_step "tsc" tsc_step
  run_step "frontend build" build_step
  run_step "contrast" node packages/lise-web/frontend/scripts/contrast-check.mjs
  run_step "i18n" node packages/lise-web/frontend/scripts/i18n-check.mjs
}

e2e_steps() {
  if [ "${SKIP_FRONTEND:-0}" = "1" ]; then
    echo "== e2e (SKIPPED: SKIP_FRONTEND=1)"
    return 0
  fi
  run_step "e2e mock" e2e_mock
  run_step "e2e real" e2e_real
}

secrets() {
  run_step "detect-secrets" uv run detect-secrets-hook --baseline .secrets.baseline "${changed[@]+"${changed[@]}"}"
}

python_gate() {
  run_step "uv lock --check" uv lock --check
  run_step "contract sync" uv run python scripts/check_contract.py
  run_step "ruff check" uv run ruff check src tests packages
  run_step "ruff format --check" uv run ruff format --check src tests packages
  run_step "mypy" uv run mypy "${MYPY_TARGETS[@]}"
  run_step "pytest --cov" uv run pytest "${PYTEST_TARGETS[@]}" -q --cov=src --cov=packages --cov-report=term-missing --cov-report=xml:coverage.xml
  run_step "bench/audit" uv run pytest bench/audit -q
  run_step "search bench 10k" uv run python bench/platform/search_bench.py
  run_step "hypotheses bench" uv run python bench/hypotheses/eval.py
  run_step "lake bench 5k" uv run python bench/platform/lake_bench.py --works 5000
  run_step "offline extract gate" uv run python -m bench.platform.live_extract_v2 --offline-verify
  run_step "receipts replay gate" uv run python -m bench.platform.live_extract_v2 --replay-receipts --assert-baseline
  run_step "bandit" uv run bandit -q -r src packages -c pyproject.toml --severity-level medium
  if [ "${SKIP_NETWORK:-0}" = "1" ]; then
    echo "== pip-audit (SKIPPED: SKIP_NETWORK=1)"
  else
    run_step "pip-audit" uv run pip-audit --skip-editable --cache-dir .pip-audit-cache
  fi
}

case "$mode" in
  fix)
    run_step "ruff check --fix" uv run ruff check --fix src tests packages bench
    run_step "ruff format" uv run ruff format src tests packages
    ;;
  fast)
    run_step "contract sync" uv run python scripts/check_contract.py
    run_step "ruff check" uv run ruff check src tests packages
    run_step "ruff format --check" uv run ruff format --check src tests packages
    run_step "mypy" uv run mypy "${MYPY_TARGETS[@]}"
    run_step "pytest" uv run pytest "${PYTEST_TARGETS[@]}" -q
    secrets
    run_step "git diff --cached --check" git diff --cached --check
    ;;
  frontend)
    frontend_steps
    e2e_steps
    run_step "git diff HEAD --check" git diff HEAD --check
    ;;
  check)
    python_gate
    secrets
    frontend_steps
    e2e_steps
    run_step "git diff HEAD --check" git diff HEAD --check
    ;;
  *)
    echo "usage: scripts/check.sh <check|fast|fix|frontend>" >&2
    exit 2
    ;;
esac
echo "ALL CHECKS PASSED ($mode)"
