"""The package imports and the demo entry point exists."""

from __future__ import annotations

import lise_web
from lise_web import demo


def test_version_is_exported() -> None:
    assert lise_web.__version__ == "0.1.0"


def test_demo_entry_point_is_callable() -> None:
    assert callable(demo.main)
