"""Console entry point: `lise-web demo` and `lise-web serve`.

The demo stand keeps its exact behaviour; serve answers the same API over the
databases a researcher passes. One entry point means one installed command and
one place that decides which mode is meant.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

__all__ = ["main"]

_USAGE = "usage: lise-web {demo,serve} [options]"


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] in ("-h", "--help"):
        print(_USAGE)
        return 0
    command, rest = arguments[0], arguments[1:]
    if command == "demo":
        from lise_web.demo import main as demo_main

        return demo_main(["demo", *rest])
    if command == "serve":
        from lise_web.serve import main as serve_main

        return serve_main(rest)
    print(f"lise-web: unknown command {command!r}\n{_USAGE}", file=sys.stderr)
    return 2
