"""python -m lise_web: the same entry point as the lise-web console script."""

from __future__ import annotations

from lise_web.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
