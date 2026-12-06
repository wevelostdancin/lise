"""The public surface the web package builds against."""

from __future__ import annotations

import inspect
import socket

import pytest

import lise_bio
from lise_bio.auditor import PreWetLabAuditor
from lise_bio.bus import BioDbBus
from lise_bio.models import DbFact, LicenseError, RecordIntegrityError, WetLabRiskFlag


def test_package_reexports_the_frozen_names() -> None:
    assert lise_bio.DbFact is DbFact
    assert lise_bio.WetLabRiskFlag is WetLabRiskFlag
    assert lise_bio.BioDbBus is BioDbBus
    assert lise_bio.PreWetLabAuditor is PreWetLabAuditor
    assert lise_bio.LicenseError is LicenseError
    assert lise_bio.RecordIntegrityError is RecordIntegrityError


def test_public_signatures_match_the_contract() -> None:
    enrich = inspect.signature(BioDbBus.enrich_entities)
    assert list(enrich.parameters) == ["self", "curies"]
    audit = inspect.signature(PreWetLabAuditor.audit)
    assert list(audit.parameters) == [
        "self",
        "store",
        "topic_id",
        "target_organism",
        "db_facts",
        "paper_ids",
    ]
    assert audit.parameters["target_organism"].default == "NCBITaxon:9606"


def test_socket_guard_blocks_a_real_connection() -> None:
    with pytest.raises(AssertionError, match="network access is forbidden"):
        socket.create_connection(("example.org", 80), timeout=1)


def test_socket_guard_blocks_udp_sendto() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        with pytest.raises(AssertionError, match="network access is forbidden"):
            sock.sendto(b"x", ("127.0.0.1", 9))
    finally:
        sock.close()
