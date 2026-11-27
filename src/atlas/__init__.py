"""Atlas: the knowledge carrier.

Typed, provenance-checked research memory. Nothing enters the corpus without
the evidence it came from: a claim names its paper and the locator of its
quote, an algorithm names its artifact digest, an experiment note with numbers
names the run that produced them.
"""

from atlas.models import (
    ENTITY_MODELS,
    Algorithm,
    Claim,
    CorpusEntity,
    Dataset,
    ExperimentNote,
    Hypothesis,
    Method,
    Paper,
)

__all__ = [
    "ENTITY_MODELS",
    "Algorithm",
    "Claim",
    "CorpusEntity",
    "Dataset",
    "ExperimentNote",
    "Hypothesis",
    "Method",
    "Paper",
]
__version__ = "0.1.0"
