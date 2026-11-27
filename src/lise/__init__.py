"""Lise: the knowledge carrier.

Typed, provenance-checked research memory. Nothing enters the corpus without
the evidence it came from: a paper names an identifier, a claim names the paper,
the locator, the exact quote and its character offsets, and every hypothesis
status is a version backed by evidence with a relation.
"""

from lise.models import (
    ENTITY_MODELS,
    Claim,
    CorpusEntity,
    Hypothesis,
    Method,
    Paper,
)

__all__ = [
    "ENTITY_MODELS",
    "Claim",
    "CorpusEntity",
    "Hypothesis",
    "Method",
    "Paper",
]
__version__ = "0.2.0"
