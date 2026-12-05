# lise-ontology

Local, offline ontology grounding for [lise](https://github.com/wevelostdancin/lise):
builds a compact SQLite index from local HGNC / UniProt / ChEBI / MONDO /
Cellosaurus / NCBI Taxonomy / MeSH dumps and resolves corpus entity names to
CURIEs without a network call.

No runtime dependencies beyond the standard library and `lise`.
