"""Local offline ontology grounding for the lise corpus."""

from __future__ import annotations

from lise_ontology.builder import BuildReport, build_ontology
from lise_ontology.grounder import GroundingBatchReport, GroundingResult, OntologyGrounder
from lise_ontology.schema import SCHEMA_VERSION

__all__ = [
    "SCHEMA_VERSION",
    "BuildReport",
    "GroundingBatchReport",
    "GroundingResult",
    "OntologyGrounder",
    "build_ontology",
]

__version__ = "0.1.0"
