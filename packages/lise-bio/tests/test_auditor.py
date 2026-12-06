"""Deterministic pre-wet-lab rules and the offline mouse-to-human gate."""

from __future__ import annotations

from pathlib import Path

import pytest

from lise.artifacts import ArtifactStore, InMemoryArtifactStore
from lise.kernel import SqliteKernel
from lise.models import Claim, EntityNode, Paper, StudyContext
from lise.service import (
    add_evidence,
    attach_claim,
    attach_context,
    attach_entity,
    attach_paper,
    create_hypothesis,
)
from lise_bio.auditor import PreWetLabAuditor, working_concentration_nM
from lise_bio.bus import BioDbBus
from lise_bio.models import DbFact, WetLabRiskFlag

ARTICLE = (
    "Mdm2 inhibition with Nutlin-3 10 uM reduces tumour growth in C57BL/6 mice. "
    "Mice received Nutlin-3 10 uM by oral gavage."
)
CLAIM_QUOTE = ARTICLE[: ARTICLE.index(".") + 1]
CONTEXT_QUOTE = ARTICLE[ARTICLE.index("Mice received") :]


def fake_fact(**overrides: object) -> DbFact:
    body: dict[str, object] = {
        "subject_curie": "UniProt:Q00987",
        "source_db": "uniprot",
        "source_release": "2026_04",
        "record_uri": "https://example.org/record",
        "record_sha256": "a" * 64,
        "license": "CC-BY-4.0",
        "facet_kind": "protein_domains",
        "summary": "test fact",
        "structured_data": {},
    }
    body.update(overrides)
    return DbFact(**body)  # type: ignore[arg-type]


def ortholog_fact(**structured: object) -> DbFact:
    return fake_fact(
        subject_curie="Ensembl:ENSMUSG00000020184",
        source_db="ensembl_orthologs",
        facet_kind="ortholog_conservation",
        license="Ensembl-No-Restriction",
        record_sha256="b" * 64,
        structured_data={
            "source_taxon_id": 10090,
            "target_taxon_id": 9606,
            "domain_mismatches": (),
            "site_mismatches": (),
            **structured,
        },
    )


def seed_corpus(
    tmp_path: Path,
    *,
    system: str = "mouse, C57BL/6",
    dosage: str = "Nutlin-3 10 uM",
    intervention: str = "Nutlin-3 10 uM",
) -> tuple[SqliteKernel, ArtifactStore, str]:
    artifacts: ArtifactStore = InMemoryArtifactStore()
    store = SqliteKernel(tmp_path / "lise.db")
    paper_id = attach_paper(
        store,
        Paper(
            title="Nutlin-3 in mouse Mdm2 tumours",
            authors=("Author A",),
            year=2024,
            pmid="98765432",
            license="CC-BY-4.0",
            allowed_use="open",
        ),
        session_id="sess-1",
        topic_id="topic-1",
        artifact_store=artifacts,
        artifact_text=ARTICLE,
    )
    context_id = attach_context(
        store,
        StudyContext(
            paper_id=paper_id,
            name="arm_1",
            system=system,
            study_type="in_vivo",
            intervention=intervention,
            locator="Methods",
            quote=CONTEXT_QUOTE,
            quote_offsets=(ARTICLE.index(CONTEXT_QUOTE), len(ARTICLE)),
            dosage_regime=dosage,
        ),
        session_id="sess-1",
        topic_id="topic-1",
        artifact_store=artifacts,
    )
    claim_id = attach_claim(
        store,
        Claim(
            text=CLAIM_QUOTE,
            paper_id=paper_id,
            locator="Results",
            quote=CLAIM_QUOTE,
            quote_offsets=(0, len(CLAIM_QUOTE)),
            context_id=context_id,
            facets={
                "system": "mouse",
                "intervention": "Nutlin-3",
                "outcome": "tumour volume",
                "direction": "decrease",
                "study_type": "in_vivo",
                "dosage": dosage,
            },
        ),
        session_id="sess-1",
        topic_id="topic-1",
        artifact_store=artifacts,
    )
    attach_entity(
        store,
        EntityNode(type="protein", label="MDM2", curie="UniProt:Q00987"),
        session_id="sess-1",
        topic_id="topic-1",
    )
    hypothesis_id = create_hypothesis(
        store, "Nutlin-3 inhibits mouse Mdm2", session_id="sess-1", topic_id="topic-1"
    )
    add_evidence(
        store,
        hypothesis_id,
        claim_id,
        justification="quoted result",
        session_id="sess-1",
    )
    return store, artifacts, claim_id


@pytest.mark.parametrize(
    ("text", "expected", "mass"),
    [
        ("Nutlin-3 10 uM", 10_000.0, False),
        ("Nutlin-3 10 µM", 10_000.0, False),
        ("Nutlin-3 10 μM", 10_000.0, False),
        ("25 nM compound", 25.0, False),
        ("2 mM compound", 2_000_000.0, False),
        ("10 mg/kg twice daily", None, True),
        ("no dose stated", None, False),
    ],
)
def test_working_concentration_parsing(text: str, expected: float | None, mass: bool) -> None:
    value, is_mass = working_concentration_nM(text)
    assert value == expected
    assert is_mass is mass


def test_site_mismatch_is_high_and_cites_the_claim(tmp_path: Path) -> None:
    store, _, claim_id = seed_corpus(tmp_path)
    fact = ortholog_fact(
        site_mismatches=({"source_pos": 303, "source_residue": "C", "target_residue": "Y"},)
    )
    flags = PreWetLabAuditor().audit(
        store, topic_id="topic-1", db_facts=[fact], target_organism="NCBITaxon:9606"
    )
    assert len(flags) == 1
    assert flags[0].severity == "high"
    assert flags[0].kind == "ortholog_site_mismatch"
    assert claim_id in flags[0].supporting_claims
    assert fact.fact_key in flags[0].supporting_db_facts


def test_domain_divergence_is_medium(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path)
    fact = ortholog_fact(domain_mismatches=({"source_pos": 45, "source_residue": "N"},))
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[fact])
    assert [(f.kind, f.severity) for f in flags] == [("ortholog_domain_divergence", "medium")]


def test_same_organism_suppresses_ortholog_flags(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path, system="Homo sapiens", dosage="")
    fact = ortholog_fact(
        site_mismatches=({"source_pos": 303},), domain_mismatches=({"source_pos": 45},)
    )
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[fact])
    assert not [f for f in flags if f.kind.startswith("ortholog_")]


def test_ortholog_missing_is_info_when_no_record_exists(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path)
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[])
    assert [f.kind for f in flags] == ["ortholog_missing"]
    assert flags[0].severity == "info"


def chembl_fact(
    values: tuple[float, ...], *, accession: str = "O15151", relation: str = "="
) -> DbFact:
    return fake_fact(
        subject_curie="ChEMBL:CHEMBL191334",
        source_db="chembl",
        facet_kind="bioactivity_panel",
        record_sha256="c" * 64,
        structured_data={
            "pref_name": "NUTLIN-3",
            "targets": {
                "CHEMBL1255126": {
                    "pref_name": "Protein Mdm4",
                    "organism": "Homo sapiens",
                    "uniprot_accession": accession,
                    "measurements": [
                        {
                            "type": "IC50",
                            "value_nM": value,
                            "relation": relation,
                            "activity_id": i,
                        }
                        for i, value in enumerate(values)
                    ],
                }
            },
        },
    )


def test_off_target_within_working_dose_is_high(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path, system="Homo sapiens")
    audited = fake_fact(subject_curie="UniProt:Q00987")
    flags = PreWetLabAuditor().audit(
        store, topic_id="topic-1", db_facts=[audited, chembl_fact((4_300.0,))]
    )
    assert [(f.kind, f.severity) for f in flags] == [("off_target_activity", "high")]
    assert "2.3" in flags[0].summary


def test_off_target_within_tenfold_dose_is_medium(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path, system="Homo sapiens")
    audited = fake_fact(subject_curie="UniProt:Q00987")
    flags = PreWetLabAuditor().audit(
        store, topic_id="topic-1", db_facts=[audited, chembl_fact((30_000.0,))]
    )
    assert [(f.kind, f.severity) for f in flags] == [("off_target_activity", "medium")]


def test_audited_target_is_not_an_off_target(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path, system="Homo sapiens")
    audited = fake_fact(subject_curie="UniProt:Q00987")
    flags = PreWetLabAuditor().audit(
        store,
        topic_id="topic-1",
        db_facts=[audited, chembl_fact((1.0,), accession="Q00987")],
    )
    assert not [f for f in flags if f.kind == "off_target_activity"]


def test_mass_dose_yields_info_only(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path, system="Homo sapiens", dosage="Nutlin-3 10 mg/kg")
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[chembl_fact((4_300.0,))])
    assert [f.kind for f in flags] == ["dosage_not_comparable"]
    assert flags[0].severity == "info"


def test_unreachable_localization_for_intracellular_target_with_antibody(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path, system="Homo sapiens", intervention="Anti-MDM2 antibody")
    fact = fake_fact(
        structured_data={"localizations": ["Nucleus", "nucleoplasm", "Cytoplasm"]},
    )
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[fact])
    assert [f.kind for f in flags] == ["unreachable_localization"]
    assert flags[0].severity == "medium"


def test_small_molecule_is_not_an_unreachable_modality(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path, system="Homo sapiens")
    fact = fake_fact(structured_data={"localizations": ["Nucleus"]})
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[fact])
    assert not [f for f in flags if f.kind == "unreachable_localization"]


def test_low_structure_confidence_is_medium(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path, system="Homo sapiens")
    fact = fake_fact(
        source_db="pdb_alphafold",
        facet_kind="structure_confidence",
        record_sha256="d" * 64,
        structured_data={"entry_id": "AF-Q00987-F1", "min_site_plddt": 60.0, "plddt": {"45": 60.0}},
    )
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[fact])
    assert [f.kind for f in flags] == ["low_structure_confidence", "no_experimental_structure"]
    assert flags[0].severity == "medium"


def test_no_experimental_structure_is_info_only_with_a_model(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path, system="Homo sapiens")
    af = fake_fact(
        source_db="pdb_alphafold",
        facet_kind="structure_confidence",
        record_sha256="e" * 64,
        structured_data={"entry_id": "AF-Q00987-F1", "min_site_plddt": 90.0},
    )
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[af])
    assert [f.kind for f in flags] == ["no_experimental_structure"]


def test_experimental_structure_suppresses_the_info_flag(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path, system="Homo sapiens")
    af = fake_fact(
        source_db="pdb_alphafold",
        facet_kind="structure_confidence",
        record_sha256="e" * 64,
        structured_data={"entry_id": "AF-Q00987-F1", "min_site_plddt": 90.0},
    )
    pdb = fake_fact(
        source_db="pdb_alphafold",
        facet_kind="structure_confidence",
        record_sha256="f" * 64,
        structured_data={"entry_id": "1YCR", "resolution_A": 2.6},
    )
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[af, pdb])
    assert not [f for f in flags if f.kind == "no_experimental_structure"]


def test_flags_are_sorted_by_severity_then_kind_then_summary(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path)
    facts = [
        ortholog_fact(
            record_sha256="1" * 64,
            domain_mismatches=({"source_pos": 45},),
            site_mismatches=({"source_pos": 303},),
        ),
        chembl_fact((4_300.0,)),
        fake_fact(subject_curie="UniProt:Q00987"),
        fake_fact(
            source_db="pdb_alphafold",
            facet_kind="structure_confidence",
            record_sha256="2" * 64,
            structured_data={"entry_id": "AF-Q00987-F1", "min_site_plddt": 90.0},
        ),
    ]
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=facts)
    assert [f.severity for f in flags] == ["high", "high", "medium", "info"]
    assert [f.kind for f in flags] == sorted(
        [f.kind for f in flags],
        key=lambda k: (
            {"high": 0, "medium": 1, "info": 2}[next(f.severity for f in flags if f.kind == k)],
            k,
        ),
    )
    assert flags == PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=facts)


def test_scope_without_topic_id_is_supported(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path)
    flags = PreWetLabAuditor().audit(
        store, db_facts=[ortholog_fact(domain_mismatches=({"source_pos": 45},))]
    )
    assert [f.kind for f in flags] == ["ortholog_domain_divergence"]


def test_bound_relation_is_not_an_off_target(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path, system="Homo sapiens")
    fact = chembl_fact((20_000.0,), relation=">")
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[fact])
    assert not [f for f in flags if f.kind == "off_target_activity"]


def test_supporting_claims_are_relevant_only(tmp_path: Path) -> None:
    store, artifacts, claim_id = seed_corpus(tmp_path)
    unrelated_id = attach_claim(
        store,
        Claim(
            text="Aspirin reduces inflammation in rats.",
            paper_id=store.corpus().by_topic("topic-1", kind="paper")[0].id,
            locator="Results",
            quote=CLAIM_QUOTE,
            quote_offsets=(0, len(CLAIM_QUOTE)),
        ),
        session_id="sess-1",
        topic_id="topic-1",
        artifact_store=artifacts,
    )
    flags = PreWetLabAuditor().audit(
        store,
        topic_id="topic-1",
        db_facts=[ortholog_fact(domain_mismatches=({"source_pos": 45},))],
    )
    assert len(flags) == 1
    assert claim_id in flags[0].supporting_claims
    assert unrelated_id not in flags[0].supporting_claims


def test_target_taxon_in_multi_taxon_corpus_suppresses_transfer_check(tmp_path: Path) -> None:
    store, artifacts, _ = seed_corpus(tmp_path)
    attach_context(
        store,
        StudyContext(
            paper_id=store.corpus().by_topic("topic-1", kind="paper")[0].id,
            name="human_arm",
            system="Homo sapiens",
            study_type="in_vitro",
            intervention="Nutlin-3 10 uM",
            locator="Methods",
            quote=CONTEXT_QUOTE,
            quote_offsets=(ARTICLE.index(CONTEXT_QUOTE), len(ARTICLE)),
        ),
        session_id="sess-1",
        topic_id="topic-1",
        artifact_store=artifacts,
    )
    flags = PreWetLabAuditor().audit(
        store,
        topic_id="topic-1",
        db_facts=[ortholog_fact(domain_mismatches=({"source_pos": 45},))],
    )
    assert not [f for f in flags if f.kind.startswith("ortholog_")]


def test_gate_scenario_mouse_to_human(tmp_path: Path) -> None:
    store, artifacts, claim_id = seed_corpus(tmp_path)
    facts = BioDbBus(artifact_store=artifacts).enrich_entities(
        [
            "UniProt:P23804",
            "UniProt:Q00987",
            "AlphaFold:AF-Q00987-F1",
            "PDB:1YCR",
            "Ensembl:ENSMUSG00000020184",
            "ChEMBL:CHEMBL191334",
        ]
    )
    for fact in facts:
        assert artifacts.get_bytes(fact.record_sha256)
    flags = PreWetLabAuditor().audit(
        store, topic_id="topic-1", target_organism="NCBITaxon:9606", db_facts=facts
    )
    kinds = [f.kind for f in flags]
    assert "ortholog_domain_divergence" in kinds
    assert "off_target_activity" in kinds
    assert any(f.kind == "off_target_activity" and f.severity == "high" for f in flags)
    assert "ortholog_site_mismatch" not in kinds
    assert {(f.kind, f.severity) for f in flags} == {
        ("off_target_activity", "high"),
        ("ortholog_domain_divergence", "medium"),
    }
    off = next(f for f in flags if f.kind == "off_target_activity")
    assert "Mdm4" in off.summary and "4300" in off.summary
    div = next(f for f in flags if f.kind == "ortholog_domain_divergence")
    assert "7 divergent residues" in div.summary
    for flag in flags:
        assert flag.supporting_claims == (claim_id,)
        assert len(flag.supporting_db_facts) == 1
    assert flags == PreWetLabAuditor().audit(
        store, topic_id="topic-1", target_organism="NCBITaxon:9606", db_facts=facts
    )
    assert all(isinstance(f, WetLabRiskFlag) for f in flags)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Nutlin-3 10 uM", "Nutlin-3 2 uM"),
        ("Nutlin-3 2 uM", "Nutlin-3 10 uM"),
    ],
)
def test_maximum_concentration_wins_in_both_orders(tmp_path: Path, first: str, second: str) -> None:
    case = tmp_path / first[-5:].replace(" ", "_")
    case.mkdir()
    store, artifacts, _ = seed_corpus(case, system="Homo sapiens", dosage=first)
    paper_id = store.corpus().by_topic("topic-1", kind="paper")[0].id
    attach_context(
        store,
        StudyContext(
            paper_id=paper_id,
            name="arm_2",
            system="Homo sapiens",
            study_type="in_vitro",
            intervention=second,
            locator="Methods",
            quote=CONTEXT_QUOTE,
            quote_offsets=(ARTICLE.index(CONTEXT_QUOTE), len(ARTICLE)),
            dosage_regime=second,
        ),
        session_id="sess-1",
        topic_id="topic-1",
        artifact_store=artifacts,
    )
    # 5 uM is above 2 uM but below 10 uM: only the maximum rule yields high.
    audited = fake_fact(subject_curie="UniProt:Q00987")
    flags = PreWetLabAuditor().audit(
        store, topic_id="topic-1", db_facts=[audited, chembl_fact((5_000.0,))]
    )
    assert [(f.kind, f.severity) for f in flags] == [("off_target_activity", "high")]


def test_string_source_taxon_id_does_not_cause_spurious_ortholog_missing(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path)
    fact = ortholog_fact(source_taxon_id="10090", target_taxon_id=9606)
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[fact])
    assert not [f for f in flags if f.kind == "ortholog_missing"]


def test_ortholog_for_another_target_taxon_is_ignored(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path)
    fact = ortholog_fact(
        target_taxon_id=10116, domain_mismatches=({"source_pos": 45, "source_residue": "N"},)
    )
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[fact])
    assert not [f for f in flags if f.kind == "ortholog_domain_divergence"]


def test_off_target_rule_skipped_without_intended_target_uniprot_facts(tmp_path: Path) -> None:
    store, _, _ = seed_corpus(tmp_path, system="Homo sapiens")
    flags = PreWetLabAuditor().audit(store, topic_id="topic-1", db_facts=[chembl_fact((100.0,))])
    assert not [f for f in flags if f.kind == "off_target_activity"]


def test_multi_taxon_citations_union_all_differing_taxons(tmp_path: Path) -> None:
    store, artifacts, claim_id = seed_corpus(tmp_path)
    paper_id = store.corpus().by_topic("topic-1", kind="paper")[0].id
    rat_context_id = attach_context(
        store,
        StudyContext(
            paper_id=paper_id,
            name="rat_arm",
            system="Rattus norvegicus",
            study_type="in_vivo",
            intervention="aspirin",
            locator="Methods",
            quote=CONTEXT_QUOTE,
            quote_offsets=(ARTICLE.index(CONTEXT_QUOTE), len(ARTICLE)),
        ),
        session_id="sess-1",
        topic_id="topic-1",
        artifact_store=artifacts,
    )
    rat_claim_id = attach_claim(
        store,
        Claim(
            text="Aspirin reduces inflammation in rats.",
            paper_id=paper_id,
            locator="Results",
            quote=CLAIM_QUOTE,
            quote_offsets=(0, len(CLAIM_QUOTE)),
            context_id=rat_context_id,
        ),
        session_id="sess-1",
        topic_id="topic-1",
        artifact_store=artifacts,
    )
    flags = PreWetLabAuditor().audit(
        store,
        topic_id="topic-1",
        db_facts=[ortholog_fact(domain_mismatches=({"source_pos": 45, "source_residue": "N"},))],
    )
    divergence = next(f for f in flags if f.kind == "ortholog_domain_divergence")
    assert claim_id in divergence.supporting_claims
    assert rat_claim_id in divergence.supporting_claims


def test_the_audit_only_reads_the_given_paper_pool(tmp_path: Path) -> None:
    """A run that read one paper must not be flagged by another paper's contexts."""
    store, _artifacts, _paper = seed_corpus(tmp_path, dosage="10 mg/kg")
    auditor = PreWetLabAuditor()
    everything = auditor.audit(store, db_facts=())
    assert any(flag.kind == "dosage_not_comparable" for flag in everything)

    scoped = auditor.audit(store, db_facts=(), paper_ids=["no-such-paper"])
    assert [flag for flag in scoped if flag.kind == "dosage_not_comparable"] == []
    store.close()
