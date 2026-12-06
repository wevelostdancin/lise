# lise-bio

The literature corpus knows what a paper claims; the open databases know what
the protein is. lise-bio is the typed seam between them: frozen open records
(UniProt, PDB/AlphaFold, Ensembl orthologs, ChEMBL bioactivity) enter only as
DbFact values that carry the release, the record URI, the sha256 of the raw
record and its licence, and PreWetLabAuditor turns those facts plus the
corpus StudyContext rows into deterministic pre-wet-lab risk flags.

Offline by default: adapters read frozen fixtures through a transport, so the
Contour A gate never touches the network. A database record is never dressed up
as a literature Claim, and a fact without a release or a digest is refused.

    from lise_bio import BioDbBus, PreWetLabAuditor

    facts = BioDbBus().enrich_entities([
        "UniProt:P23804", "UniProt:Q00987", "AlphaFold:AF-Q00987-F1",
        "PDB:1YCR", "Ensembl:ENSMUSG00000020184", "ChEMBL:CHEMBL191334",
    ])
    flags = PreWetLabAuditor().audit(
        store, topic_id=topic, target_organism="NCBITaxon:9606", db_facts=facts
    )

Frozen snapshots live in src/lise_bio/data/fixtures/<source_db>/ with a
sha256-checked SOURCES.json. Licences are gated explicitly: CC0-1.0,
CC-BY-4.0, CC-BY-SA-4.0/3.0, Public Domain and the Ensembl no-restriction
disclaimer (labelled Ensembl-No-Restriction, not an SPDX id) are admitted;
unknown, proprietary and CC-BY-NC records are refused. Raw bytes stay in the
ArtifactStore under record_sha256; DbFact.record_uri remains the upstream
record URL a reviewer can follow.

The full interface is fixed in [CONTRACT.md](../../CONTRACT.md) and the
execution plan in [PLATFORM_ROADMAP.md](../../docs/plans/PLATFORM_ROADMAP.md)
(Заход 5). Retrieval recipe and corrections:
[notes](../../docs/notes/2026-12-06-z5-bio-notes.md);
measurement report: [report](../../docs/reports/2026-12-06-z5-bio-bus.md).
