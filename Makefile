# Один гейт: локально и в CI запускается один и тот же scripts/check.sh.
# check занимает ~2 минуты (python + безопасность + фронтенд + e2e).
.PHONY: check fast fix frontend help

help:
	@echo "make check     полный локальный гейт (= CI)"
	@echo "make fast      цикл перед коммитом (ruff, mypy, pytest, секреты)"
	@echo "make fix       автофиксация ruff/format"
	@echo "make frontend  tsc, build, contrast, e2e mock и real"

check:
	./scripts/check.sh check

fast:
	./scripts/check.sh fast

fix:
	./scripts/check.sh fix

frontend:
	./scripts/check.sh frontend
