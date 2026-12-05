# lise-bio

The literature corpus knows what a paper claims; the open databases know what
the protein is. `lise-bio` is the typed seam between them: frozen open records
(UniProt, PDB/AlphaFold, Ensembl orthologs, ChEMBL bioactivity) enter only as
`DbFact` values that carry the release, the record URI, the sha256 of the raw
record and its licence, and `PreWetLabAuditor` turns those facts plus the
corpus's `StudyContext` rows into deterministic pre-wet-lab risk flags.

Offline by default: adapters read frozen fixtures through a transport, so the
Contour A gate never touches the network. A database record is never dressed up
as a literature `Claim`, and a fact without a release or a digest is refused.

The full interface is fixed in [CONTRACT.md](../../CONTRACT.md) and the
execution plan in [PLATFORM_ROADMAP.md](../../docs/plans/PLATFORM_ROADMAP.md)
(Заход 5).
