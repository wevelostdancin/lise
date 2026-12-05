"""The package imports without touching the network or the lise core."""

from __future__ import annotations

import lise_bio


def test_version_is_exported() -> None:
    assert lise_bio.__version__ == "0.1.0"
