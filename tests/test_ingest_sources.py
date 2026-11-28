"""Contract tests for the six deterministic L0 source adapters.

Every response here comes from a fake transport: no test in this module touches
the network. The fixtures are the smallest documents that still have the shape
of a real source response.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from lise.ingest.cache import HttpCache
from lise.ingest.errors import HttpNotFound
from lise.ingest.http import HttpClient, HttpRequest, RawResponse
from lise.ingest.records import SourceId
from lise.ingest.sources import (
    ADAPTERS,
    SOURCE_NAMES,
    ArxivSource,
    BioRxivSource,
    CrossrefSource,
    EuropePmcSource,
    MedRxivSource,
    OpenAlexSource,
    PubMedSource,
    build_adapter,
)

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
AT = NOW.isoformat()


def _json_body(payload: Any) -> bytes:
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def _client(
    responder: Callable[[HttpRequest], bytes], *, contact: str = ""
) -> tuple[HttpClient, list[HttpRequest]]:
    calls: list[HttpRequest] = []

    def transport(request: HttpRequest) -> RawResponse:
        calls.append(request)
        return RawResponse(
            status=200,
            headers={"Content-Type": "application/octet-stream"},
            body=responder(request),
            url=request.url,
        )

    client = HttpClient(
        transport=transport,
        contact=contact,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now=lambda: NOW,
    )
    return client, calls


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query, keep_blank_values=True)


def _sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


# -- OpenAlex -----------------------------------------------------------


def _oa_work(**changes: Any) -> dict[str, Any]:
    work: dict[str, Any] = {
        "id": "https://openalex.org/W1",
        "doi": "https://doi.org/10.1000/ABC",
        "title": "A Study",
        "display_name": "A Study Display",
        "publication_year": 2021,
        "publication_date": "2021-03-04",
        "ids": {
            "pmid": "https://pubmed.ncbi.nlm.nih.gov/42",
            "pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC4221854",
            "arxiv": "https://arxiv.org/abs/1304.1068v2",
        },
        "authorships": [
            {"author": {"display_name": "Ada Lovelace"}},
            {"author": {"display_name": "Alan Turing"}},
        ],
        "abstract_inverted_index": {"Study": [0], "A": [1], "Great": [2], "Result": [3]},
        "primary_location": {"license": "cc-by"},
        "best_oa_location": {"license": "cc-by-nc"},
        "open_access": {"is_oa": True, "oa_url": "https://example.org/a.pdf"},
        "is_retracted": False,
        "is_pulled": False,
        "pull_notice_works": [],
        "referenced_works": ["https://openalex.org/W2", "https://openalex.org/W3"],
        "type": "article",
    }
    work.update(changes)
    return work


def _oa_body(*works: dict[str, Any]) -> bytes:
    return _json_body({"meta": {"count": len(works)}, "results": list(works)})


def test_openalex_maps_work_fields_and_provenance() -> None:
    body = _oa_body(_oa_work())
    client, calls = _client(lambda _: body)
    adapter = OpenAlexSource(client)

    records = adapter._fetch_batch([SourceId("doi", "10.1000/ABC")])

    record = records["doi:10.1000/abc"]
    assert record.source == "openalex"
    assert record.source_id == "W1"
    assert record.title == "A Study"
    assert record.authors == ("Ada Lovelace", "Alan Turing")
    assert record.year == 2021
    assert record.abstract == "Study A Great Result"
    assert record.doi == "https://doi.org/10.1000/ABC"
    assert record.pmid == "https://pubmed.ncbi.nlm.nih.gov/42"
    assert record.pmcid == "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC4221854"
    assert record.openalex_id == "https://openalex.org/W1"
    assert record.arxiv_id == "https://arxiv.org/abs/1304.1068v2"
    assert record.published_at == "2021-03-04"
    assert record.license == "cc-by"
    assert record.is_retracted is False
    assert record.retraction_checked_at is None
    assert record.referenced_works == ("W2", "W3")
    assert record.full_text_url == ""
    assert record.full_text_kind == ""
    assert record.retraction_notices == ()
    assert record.correction_notices == ()
    assert record.concern_notices == ()
    assert record.source_url == calls[0].url
    assert record.raw_sha256 == _sha(body)
    assert record.retrieved_at == AT


def test_openalex_title_falls_back_to_display_name() -> None:
    body = _oa_body(_oa_work(title=None))
    client, _ = _client(lambda _: body)

    record = OpenAlexSource(client)._fetch_batch([SourceId("doi", "10.1000/abc")])[
        "doi:10.1000/abc"
    ]

    assert record.title == "A Study Display"


@pytest.mark.parametrize("index", [{}, None])
def test_openalex_empty_inverted_index_gives_empty_abstract(index: Any) -> None:
    body = _oa_body(_oa_work(abstract_inverted_index=index))
    client, _ = _client(lambda _: body)

    record = OpenAlexSource(client)._fetch_batch([SourceId("doi", "10.1000/abc")])[
        "doi:10.1000/abc"
    ]

    assert record.abstract == ""


def test_openalex_pull_notice_retraction_is_flagged_and_recorded() -> None:
    work = _oa_work(
        pull_notice_works=[
            {"id": "https://openalex.org/W9", "link_type": "retraction"},
            {"id": "https://openalex.org/W10", "link_type": "correction"},
        ]
    )
    body = _oa_body(work)
    client, _ = _client(lambda _: body)

    record = OpenAlexSource(client)._fetch_batch([SourceId("doi", "10.1000/abc")])[
        "doi:10.1000/abc"
    ]

    assert record.is_retracted is True
    assert record.retraction_notices == ("https://openalex.org/W9",)
    assert record.correction_notices == ()


def test_openalex_groups_requests_by_scheme_and_keeps_each_provenance() -> None:
    bodies = {
        "doi": _oa_body(
            _oa_work(doi="https://doi.org/10.1000/a", id="https://openalex.org/WA"),
            _oa_work(
                doi="https://doi.org/10.48550/arxiv.2101.00001",
                id="https://openalex.org/WB",
                ids={"arxiv": "https://arxiv.org/abs/2101.00001"},
            ),
        ),
        "pmid": _oa_body(
            _oa_work(
                id="https://openalex.org/WC", ids={"pmid": "https://pubmed.ncbi.nlm.nih.gov/42"}
            )
        ),
        "pmcid": _oa_body(
            _oa_work(
                id="https://openalex.org/WD",
                ids={"pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1"},
            )
        ),
        "openalex": _oa_body(_oa_work(id="https://openalex.org/W7", doi=None)),
    }
    client, calls = _client(
        lambda request: bodies[_query(request.url)["filter"][0].split(":", 1)[0]]
    )

    records = OpenAlexSource(client)._fetch_batch(
        [
            SourceId("doi", "10.1000/a"),
            SourceId("arxiv", "2101.00001"),
            SourceId("pmid", "42"),
            SourceId("pmcid", "PMC1"),
            SourceId("openalex_id", "W7"),
        ]
    )

    filters = [_query(call.url)["filter"][0] for call in calls]
    assert len(calls) == 4
    assert "doi:10.1000/a|10.48550/arxiv.2101.00001" in filters
    assert "pmid:42" in filters
    assert "pmcid:PMC1" in filters
    assert "openalex:W7" in filters
    assert set(records) == {
        "doi:10.1000/a",
        "arxiv:2101.00001",
        "pmid:42",
        "pmcid:PMC1",
        "openalex_id:W7",
    }
    doi_call = next(call for call in calls if _query(call.url)["filter"][0].startswith("doi:"))
    assert records["doi:10.1000/a"].source_url == doi_call.url
    assert records["doi:10.1000/a"].raw_sha256 == _sha(bodies["doi"])
    assert records["arxiv:2101.00001"].source_url == doi_call.url
    assert records["arxiv:2101.00001"].raw_sha256 == _sha(bodies["doi"])
    assert records["pmid:42"].raw_sha256 == _sha(bodies["pmid"])


def test_openalex_mailto_is_present_only_with_a_contact() -> None:
    body = _oa_body()
    client, calls = _client(lambda _: body, contact="reader@example.org")
    OpenAlexSource(client)._fetch_batch([SourceId("doi", "10.1000/a")])
    assert _query(calls[0].url)["mailto"] == ["reader@example.org"]

    client, calls = _client(lambda _: body)
    OpenAlexSource(client)._fetch_batch([SourceId("doi", "10.1000/a")])
    assert "mailto" not in _query(calls[0].url)


def test_openalex_missing_work_is_absent_from_batch() -> None:
    body = _oa_body(_oa_work(doi="https://doi.org/10.1000/a", id="https://openalex.org/WA"))
    client, _ = _client(lambda _: body)

    records = OpenAlexSource(client)._fetch_batch(
        [SourceId("doi", "10.1000/a"), SourceId("doi", "10.1000/missing")]
    )

    assert set(records) == {"doi:10.1000/a"}


# -- Crossref -----------------------------------------------------------


def _cr_message(**changes: Any) -> dict[str, Any]:
    message: dict[str, Any] = {
        "DOI": "10.1000/abc",
        "title": ["A Crossref Study"],
        "author": [{"given": "Ada", "family": "Lovelace"}, {"name": "The Consortium"}],
        "issued": {"date-parts": [[2020, 5, 6]]},
        "published": {"date-parts": [[2020, 5, 7]]},
        "container-title": ["Journal of Tests"],
        "abstract": "<jats:p>First <italic>line</italic>.</jats:p><jats:p>Second.</jats:p>",
        "license": [
            {"URL": "https://creativecommons.org/licenses/by/4.0/"},
            {"URL": "https://example.org/other"},
        ],
        "reference": [{"DOI": "10.1000/ref1"}, {"DOI": "10.1000/ref2"}],
    }
    message.update(changes)
    return message


def _cr_body(*messages: dict[str, Any]) -> bytes:
    return _json_body({"message": messages[0]})


def test_crossref_maps_message_fields_and_provenance() -> None:
    body = _cr_body(_cr_message())
    client, calls = _client(lambda _: body)

    record = CrossrefSource(client)._fetch_batch([SourceId("doi", "10.1000/ABC")])[
        "doi:10.1000/abc"
    ]

    assert record.source == "crossref"
    assert record.source_id == "10.1000/abc"
    assert record.title == "A Crossref Study"
    assert record.authors == ("Lovelace Ada", "The Consortium")
    assert record.year == 2020
    assert record.published_at == "2020-05-06"
    assert record.abstract == "First line. Second."
    assert record.license == "https://creativecommons.org/licenses/by/4.0/"
    assert record.doi == "10.1000/abc"
    assert record.pmid is None
    assert record.pmcid is None
    assert record.openalex_id is None
    assert record.arxiv_id is None
    assert record.referenced_works == ("10.1000/ref1", "10.1000/ref2")
    assert record.full_text_url == ""
    assert record.is_retracted is False
    assert record.source_url == calls[0].url
    assert record.raw_sha256 == _sha(body)
    assert record.retrieved_at == AT


@pytest.mark.parametrize(
    ("notice_type", "retracted"),
    [
        ("retraction", True),
        ("withdrawal", True),
        ("removal", True),
        ("correction", False),
    ],
)
def test_crossref_updated_by_direction(notice_type: str, retracted: bool) -> None:
    message = _cr_message(
        **{
            "updated-by": [
                {
                    "DOI": "10.1000/notice",
                    "type": notice_type,
                    "updated": {"date-time": "2021-02-03T00:00:00Z"},
                    "label": "notice",
                }
            ]
        }
    )
    client, _ = _client(lambda _: _cr_body(message))

    record = CrossrefSource(client)._fetch_batch([SourceId("doi", "10.1000/abc")])[
        "doi:10.1000/abc"
    ]

    assert record.is_retracted is retracted
    if retracted:
        assert record.retraction_notices == ("10.1000/notice",)
        assert record.correction_notices == ()
    else:
        assert record.retraction_notices == ()
        assert record.correction_notices == ("10.1000/notice",)
    assert record.concern_notices == ()


def test_crossref_concern_and_erratum_are_classified() -> None:
    message = _cr_message(
        **{
            "updated-by": [
                {"DOI": "10.1000/concern", "type": "expression-of-concern"},
                {"DOI": "10.1000/erratum", "type": "erratum"},
            ]
        }
    )
    client, _ = _client(lambda _: _cr_body(message))

    record = CrossrefSource(client)._fetch_batch([SourceId("doi", "10.1000/abc")])[
        "doi:10.1000/abc"
    ]

    assert record.is_retracted is False
    assert record.retraction_notices == ()
    assert record.concern_notices == ("10.1000/concern",)
    assert record.correction_notices == ("10.1000/erratum",)


def test_crossref_update_to_never_retracts_the_notice() -> None:
    message = _cr_message(
        **{
            "DOI": "10.1000/notice",
            "update-to": [{"DOI": "10.1000/original", "type": "retraction"}],
        }
    )
    client, _ = _client(lambda _: _cr_body(message))

    record = CrossrefSource(client)._fetch_batch([SourceId("doi", "10.1000/notice")])[
        "doi:10.1000/notice"
    ]

    assert record.is_retracted is False
    assert record.retraction_notices == ()


def test_crossref_abstract_empty_and_published_date_fallback() -> None:
    message = _cr_message(abstract="", issued={}, published={"date-parts": [[2019, 7]]})
    client, _ = _client(lambda _: _cr_body(message))

    record = CrossrefSource(client)._fetch_batch([SourceId("doi", "10.1000/abc")])[
        "doi:10.1000/abc"
    ]

    assert record.abstract == ""
    assert record.year == 2019
    assert record.published_at == "2019-07-01"


def test_crossref_uses_one_quoted_request_per_doi_and_skips_other_schemes() -> None:
    def responder(request: HttpRequest) -> bytes:
        if "10.1000%2Fa" in request.url:
            return _cr_body(_cr_message(DOI="10.1000/a"))
        return _cr_body(_cr_message(DOI="10.1000/b"))

    client, calls = _client(responder)

    records = CrossrefSource(client)._fetch_batch(
        [SourceId("doi", "10.1000/a"), SourceId("doi", "10.1000/b"), SourceId("pmid", "42")]
    )

    assert len(calls) == 2
    assert all(call.url.startswith("https://api.crossref.org/works/10.1000%2F") for call in calls)
    assert set(records) == {"doi:10.1000/a", "doi:10.1000/b"}
    assert records["doi:10.1000/a"].source_url == calls[0].url


def test_crossref_missing_doi_is_absent_from_batch() -> None:
    def responder(request: HttpRequest) -> bytes:
        if "10.1000%2Fmissing" in request.url:
            raise HttpNotFound(404, request.url)
        return _cr_body(_cr_message(DOI="10.1000/a"))

    client, _ = _client(responder)

    records = CrossrefSource(client)._fetch_batch(
        [SourceId("doi", "10.1000/a"), SourceId("doi", "10.1000/missing")]
    )

    assert set(records) == {"doi:10.1000/a"}


# -- PubMed -------------------------------------------------------------


def _comments(*entries: tuple[str, str]) -> str:
    items = "".join(
        f'<CommentsCorrections RefType="{kind}"><PMID>{pid}</PMID></CommentsCorrections>'
        for kind, pid in entries
    )
    return f"<CommentsCorrectionsList>{items}</CommentsCorrectionsList>"


def _pubmed_xml(
    *,
    pmid: str = "42",
    comments: str = "",
    pub_types: tuple[str, ...] = ("Journal Article",),
    pubdate: str = "<Year>2020</Year><Month>05</Month><Day>06</Day>",
) -> bytes:
    types = "".join(f"<PublicationType>{item}</PublicationType>" for item in pub_types)
    return f"""<?xml version="1.0"?>
<PubmedArticleSet>
<PubmedArticle>
 <MedlineCitation><PMID Version="1">{pmid}</PMID><Article>
  <ArticleTitle>A PubMed Study.</ArticleTitle>
  <Abstract>
   <AbstractText Label="BACKGROUND">Some background.</AbstractText>
   <AbstractText Label="METHODS">We tested.</AbstractText>
   <AbstractText>Plain text.</AbstractText>
  </Abstract>
  <AuthorList>
   <Author><LastName>Lovelace</LastName><Initials>A</Initials></Author>
   <Author><CollectiveName>The Group</CollectiveName></Author>
  </AuthorList>
  <PublicationTypeList>{types}</PublicationTypeList>
  <Journal><JournalIssue><PubDate>{pubdate}</PubDate></JournalIssue></Journal>
 </Article>
 {comments}
 </MedlineCitation>
 <PubmedData>
  <ArticleIdList>
   <ArticleId IdType="doi">10.1000/pubmed</ArticleId>
   <ArticleId IdType="pmc">PMC4221854</ArticleId>
  </ArticleIdList>
 </PubmedData>
</PubmedArticle>
</PubmedArticleSet>
""".encode()


def test_pubmed_maps_article_fields_and_provenance() -> None:
    body = _pubmed_xml()
    client, calls = _client(lambda _: body)

    record = PubMedSource(client)._fetch_batch([SourceId("pmid", "42")])["pmid:42"]

    assert record.source == "pubmed"
    assert record.source_id == "42"
    assert record.title == "A PubMed Study."
    assert record.authors == ("Lovelace A", "The Group")
    assert record.year == 2020
    assert record.published_at == "2020-05-06"
    assert record.abstract == ("BACKGROUND: Some background.\n\nMETHODS: We tested.\n\nPlain text.")
    assert record.license == ""
    assert record.pmid == "42"
    assert record.doi == "10.1000/pubmed"
    assert record.pmcid == "PMC4221854"
    assert record.is_retracted is False
    assert record.referenced_works == ()
    assert record.full_text_url == ""
    assert record.source_url == calls[0].url
    assert record.raw_sha256 == _sha(body)
    assert record.retrieved_at == AT


def test_pubmed_sends_one_request_with_all_pmids_and_contact() -> None:
    def responder(request: HttpRequest) -> bytes:
        ids = _query(request.url)["id"][0].split(",")
        articles = [
            _pubmed_xml(pmid=item).split(b"<PubmedArticle>", 1)[1].split(b"</PubmedArticle>", 1)[0]
            for item in ids
        ]
        body = b'<?xml version="1.0"?><PubmedArticleSet>'
        body += b"".join(b"<PubmedArticle>" + article + b"</PubmedArticle>" for article in articles)
        return body + b"</PubmedArticleSet>"

    client, calls = _client(responder, contact="reader@example.org")

    records = PubMedSource(client)._fetch_batch(
        [SourceId("pmid", "42"), SourceId("pmid", "43"), SourceId("doi", "10.1000/x")]
    )

    assert len(calls) == 1
    params = _query(calls[0].url)
    assert params["db"] == ["pubmed"]
    assert params["id"] == ["42,43"]
    assert params["retmode"] == ["xml"]
    assert params["rettype"] == ["abstract"]
    assert params["tool"] == ["lise"]
    assert params["email"] == ["reader@example.org"]
    assert set(records) == {"pmid:42", "pmid:43"}


def test_pubmed_retraction_in_and_publication_type_retract() -> None:
    body = _pubmed_xml(comments=_comments(("RetractionIn", "99")))
    client, _ = _client(lambda _: body)
    record = PubMedSource(client)._fetch_batch([SourceId("pmid", "42")])["pmid:42"]
    assert record.is_retracted is True
    assert record.retraction_notices == ("99",)
    assert record.correction_notices == ()
    assert record.concern_notices == ()

    body = _pubmed_xml(pub_types=("Journal Article", "Retracted Publication"))
    client, _ = _client(lambda _: body)
    record = PubMedSource(client)._fetch_batch([SourceId("pmid", "42")])["pmid:42"]
    assert record.is_retracted is True
    assert record.retraction_notices == ()


def test_pubmed_notice_and_concern_directions() -> None:
    body = _pubmed_xml(
        comments=_comments(
            ("RetractionOf", "7"),
            ("ExpressionOfConcernIn", "8"),
            ("ErratumIn", "9"),
        )
    )
    client, _ = _client(lambda _: body)

    record = PubMedSource(client)._fetch_batch([SourceId("pmid", "42")])["pmid:42"]

    assert record.is_retracted is False
    assert record.retraction_notices == ()
    assert record.concern_notices == ("8",)
    assert record.correction_notices == ("9",)


def test_pubmed_month_name_and_medline_date_year() -> None:
    named = _pubmed_xml(pubdate="<Year>2021</Year><Month>Jan</Month><Day>15</Day>")
    client, _ = _client(lambda _: named)
    record = PubMedSource(client)._fetch_batch([SourceId("pmid", "42")])["pmid:42"]
    assert record.year == 2021
    assert record.published_at == "2021-01-15"

    medline = _pubmed_xml(pubdate="<MedlineDate>2019 Jan-Feb</MedlineDate>")
    client, _ = _client(lambda _: medline)
    record = PubMedSource(client)._fetch_batch([SourceId("pmid", "42")])["pmid:42"]
    assert record.year == 2019


def test_pubmed_empty_article_set_returns_empty_batch() -> None:
    client, _ = _client(lambda _: b"<PubmedArticleSet/>")
    assert PubMedSource(client)._fetch_batch([SourceId("pmid", "42")]) == {}


def test_pubmed_missing_article_is_absent_from_batch() -> None:
    client, _ = _client(lambda _: _pubmed_xml(pmid="42"))
    records = PubMedSource(client)._fetch_batch([SourceId("pmid", "42"), SourceId("pmid", "43")])
    assert set(records) == {"pmid:42"}


# -- Europe PMC ---------------------------------------------------------


def _epmc_hit(**changes: Any) -> dict[str, Any]:
    hit: dict[str, Any] = {
        "id": "42",
        "source": "MED",
        "pmid": "42",
        "pmcid": "PMC4221854",
        "doi": "10.1000/epmc",
        "title": "An EPMC Study",
        "authorList": {"author": [{"fullName": "Lovelace A"}, {"fullName": "Turing A"}]},
        "journalInfo": {"journal": {"title": "Journal"}},
        "pubYear": "2020",
        "firstPublicationDate": "2020-02-03",
        "abstractText": "<p>First.</p><p>Second.</p>",
        "license": "cc by",
        "isOpenAccess": "Y",
        "inEPMC": "Y",
        "inPMC": "Y",
        "fullTextUrlList": {"fullTextUrl": []},
        "commentCorrectionList": {"commentCorrection": []},
    }
    hit.update(changes)
    return hit


def _epmc_body(*hits: dict[str, Any]) -> bytes:
    return _json_body({"hitCount": len(hits), "resultList": {"result": list(hits)}})


def test_epmc_maps_result_fields_and_provenance() -> None:
    body = _epmc_body(_epmc_hit())
    client, calls = _client(lambda _: body)

    record = EuropePmcSource(client)._fetch_batch([SourceId("pmid", "42")])["pmid:42"]

    assert record.source == "europepmc"
    assert record.source_id == "42"
    assert record.title == "An EPMC Study"
    assert record.authors == ("Lovelace A", "Turing A")
    assert record.year == 2020
    assert record.published_at == "2020-02-03"
    assert record.abstract == "First. Second."
    assert record.license == "cc by"
    assert record.pmid == "42"
    assert record.pmcid == "PMC4221854"
    assert record.doi == "10.1000/epmc"
    assert record.is_retracted is False
    assert record.referenced_works == ()
    assert record.retraction_notices == ()
    assert record.full_text_url == (
        "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC4221854/fullTextXML"
    )
    assert record.full_text_kind == "jats"
    assert record.source_url == calls[0].url
    assert record.raw_sha256 == _sha(body)
    assert record.retrieved_at == AT


def test_epmc_author_string_fallback() -> None:
    hit = _epmc_hit(authorList={}, authorString="Lovelace A, Turing A")
    client, _ = _client(lambda _: _epmc_body(hit))
    record = EuropePmcSource(client)._fetch_batch([SourceId("pmid", "42")])["pmid:42"]
    assert record.authors == ("Lovelace A", "Turing A")


def test_epmc_full_text_only_when_in_epmc_with_pmcid() -> None:
    jats = b"<article><title>Full text</title></article>"
    hit = _epmc_hit()
    no_epmc = _epmc_hit(pmid="43", id="43", inEPMC="N")
    no_pmcid = _epmc_hit(pmid="44", id="44", pmcid="")

    def responder(request: HttpRequest) -> bytes:
        if "efetch.fcgi" in request.url or request.url.endswith("/fullTextXML"):
            return jats
        return _epmc_body(hit, no_epmc, no_pmcid)

    client, calls = _client(responder)
    adapter = EuropePmcSource(client)
    records = adapter._fetch_batch(
        [SourceId("pmid", "42"), SourceId("pmid", "43"), SourceId("pmid", "44")]
    )

    assert records["pmid:42"].full_text_url.endswith("/PMC4221854/fullTextXML")
    assert records["pmid:43"].full_text_url == ""
    assert records["pmid:44"].full_text_url == ""
    assert adapter._full_text_url(records["pmid:43"]) is None

    payload = adapter.fetch_full_text(records["pmid:42"], now=NOW)
    assert payload is not None
    assert payload.kind == "jats"
    assert payload.raw == jats
    assert payload.url.startswith("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi")
    assert "PMC4221854" in payload.url
    assert payload.sha256 == _sha(jats)
    assert calls[-1].url == payload.url
    assert adapter.fetch_full_text(records["pmid:43"], now=NOW) is None
    assert adapter.fetch_full_text(records["pmid:44"], now=NOW) is None


def test_full_text_falls_back_to_epmc_when_ncbi_fails() -> None:
    jats = b"<article><title>Full text</title></article>"
    hit = _epmc_hit()
    calls: list[str] = []

    def transport(request: HttpRequest) -> RawResponse:
        calls.append(request.url)
        if "efetch.fcgi" in request.url:
            return RawResponse(status=404, headers={}, body=b"", url=request.url)
        if request.url.endswith("/fullTextXML"):
            return RawResponse(status=200, headers={}, body=jats, url=request.url)
        return RawResponse(status=200, headers={}, body=_epmc_body(hit), url=request.url)

    client = HttpClient(
        transport=transport,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now=lambda: NOW,
    )
    adapter = EuropePmcSource(client)
    record = adapter._fetch_batch([SourceId("pmid", "42")])["pmid:42"]

    payload = adapter.fetch_full_text(record, now=NOW)

    assert payload is not None
    assert payload.raw == jats
    assert payload.url.endswith("/PMC4221854/fullTextXML")
    assert any("efetch.fcgi" in url for url in calls)


def test_epmc_full_text_requires_open_access() -> None:
    hit = _epmc_hit(isOpenAccess="N")
    client, _ = _client(lambda _: _epmc_body(hit))

    record = EuropePmcSource(client)._fetch_batch([SourceId("pmid", "42")])["pmid:42"]

    assert record.full_text_url == ""
    assert record.full_text_kind == ""


@pytest.mark.parametrize(
    ("kind", "retracted", "field", "expected"),
    [
        ("Retraction in", True, "retraction_notices", ("99",)),
        ("Retraction of", False, "retraction_notices", ()),
        ("Expression of concern in", False, "concern_notices", ("99",)),
        ("Erratum in", False, "correction_notices", ("99",)),
        ("Correction", False, "correction_notices", ("99",)),
    ],
)
def test_epmc_comment_correction_directions(
    kind: str, retracted: bool, field: str, expected: tuple[str, ...]
) -> None:
    hit = _epmc_hit(
        commentCorrectionList={
            "commentCorrection": [{"type": kind, "id": "99", "reference": "ref"}]
        }
    )
    client, _ = _client(lambda _: _epmc_body(hit))

    record = EuropePmcSource(client)._fetch_batch([SourceId("pmid", "42")])["pmid:42"]

    assert record.is_retracted is retracted
    assert getattr(record, field) == expected
    assert record.retraction_checked_at is None


def test_epmc_query_contains_every_id_and_only_supported_schemes() -> None:
    client, calls = _client(lambda _: _epmc_body())

    records = EuropePmcSource(client)._fetch_batch(
        [
            SourceId("doi", "10.1000/x"),
            SourceId("pmid", "42"),
            SourceId("pmcid", "PMC1"),
            SourceId("arxiv", "2101.00001"),
            SourceId("openalex_id", "W1"),
        ]
    )

    assert records == {}
    assert len(calls) == 1
    params = _query(calls[0].url)
    query = params["query"][0]
    assert "(EXT_ID:42 AND SRC:MED)" in query
    assert "PMCID:PMC1" in query
    assert 'DOI:"10.1000/x"' in query
    assert "2101.00001" not in query
    assert "W1" not in query
    assert params["format"] == ["json"]
    assert params["resultType"] == ["core"]
    assert params["pageSize"] == ["25"]


def test_epmc_missing_hit_is_absent_from_batch() -> None:
    client, _ = _client(lambda _: _epmc_body(_epmc_hit(pmid="42")))
    records = EuropePmcSource(client)._fetch_batch([SourceId("pmid", "42"), SourceId("pmid", "99")])
    assert set(records) == {"pmid:42"}


# -- arXiv --------------------------------------------------------------


def _arxiv_entry(
    *,
    ident: str = "http://arxiv.org/abs/2101.00001v2",
    title: str = "A Preprint",
    summary: str = "A long summary line.",
    published: str = "2021-01-01T00:00:00Z",
    authors: tuple[str, ...] = ("Ada Lovelace", "Alan Turing"),
    doi: str = "10.48550/arxiv.2101.00001",
) -> str:
    names = "".join(f"<author><name>{name}</name></author>" for name in authors)
    doi_tag = f"<arxiv:doi>{doi}</arxiv:doi>" if doi else ""
    return f"""<entry>
 <id>{ident}</id><title>{title}</title><summary>{summary}</summary>
 <published>{published}</published>{names}{doi_tag}
 <link rel="alternate" href="{ident}"/>
</entry>"""


def _arxiv_xml(*entries: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom"'
        ' xmlns:arxiv="http://arxiv.org/schemas/atom">' + "".join(entries) + "</feed>"
    ).encode("utf-8")


def test_arxiv_maps_atom_entry_and_provenance() -> None:
    body = _arxiv_xml(_arxiv_entry())
    client, calls = _client(lambda _: body)

    record = ArxivSource(client)._fetch_batch([SourceId("arxiv", "2101.00001")])["arxiv:2101.00001"]

    assert record.source == "arxiv"
    assert record.source_id == "2101.00001"
    assert record.title == "A Preprint"
    assert record.authors == ("Ada Lovelace", "Alan Turing")
    assert record.year == 2021
    assert record.abstract == "A long summary line."
    assert record.arxiv_id == "2101.00001"
    assert record.doi == "10.48550/arxiv.2101.00001"
    assert record.published_at == "2021-01-01"
    assert record.license == ""
    assert record.is_retracted is False
    assert record.referenced_works == ()
    assert record.full_text_url == ""
    assert record.retraction_notices == ()
    assert record.source_url == calls[0].url
    assert record.raw_sha256 == _sha(body)
    assert record.retrieved_at == AT


def test_arxiv_id_list_and_scheme_filter() -> None:
    def responder(request: HttpRequest) -> bytes:
        ids = _query(request.url)["id_list"][0].split(",")
        return _arxiv_xml(*[_arxiv_entry(ident=f"http://arxiv.org/abs/{item}v1") for item in ids])

    client, calls = _client(responder)

    records = ArxivSource(client)._fetch_batch(
        [SourceId("arxiv", "2101.00001"), SourceId("arxiv", "2101.00002"), SourceId("pmid", "42")]
    )

    assert len(calls) == 1
    params = _query(calls[0].url)
    assert params["id_list"] == ["2101.00001,2101.00002"]
    assert params["max_results"] == ["50"]
    assert set(records) == {"arxiv:2101.00001", "arxiv:2101.00002"}


def test_arxiv_skips_error_entries_and_allows_empty_summary() -> None:
    client, _ = _client(
        lambda _: _arxiv_xml(
            _arxiv_entry(ident="http://arxiv.org/api/errors#bad", summary="nope"),
            _arxiv_entry(ident="http://arxiv.org/abs/2101.00009v1", summary="", doi=""),
        )
    )

    records = ArxivSource(client)._fetch_batch([SourceId("arxiv", "2101.00009")])

    assert set(records) == {"arxiv:2101.00009"}
    assert records["arxiv:2101.00009"].abstract == ""
    assert records["arxiv:2101.00009"].doi is None


def test_arxiv_missing_entry_is_absent_from_batch() -> None:
    client, _ = _client(lambda _: _arxiv_xml(_arxiv_entry()))
    records = ArxivSource(client)._fetch_batch(
        [SourceId("arxiv", "2101.00001"), SourceId("arxiv", "2101.00099")]
    )
    assert set(records) == {"arxiv:2101.00001"}


# -- bioRxiv / medRxiv --------------------------------------------------


def _preprint_item(**changes: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "title": "A BioRxiv Paper",
        "authors": "Lovelace, A; Turing, A; The Group",
        "author_corresponding": "Lovelace, A",
        "doi": "10.1101/2020.01.02.123456",
        "date": "2020-01-02",
        "version": "1",
        "type": "article",
        "license": "cc_by",
        "category": "bioinformatics",
        "jatsxml": "https://api.biorxiv.org/-cloudflare/jatsxml",
        "abstract": "<p>Intro O_FIG<FIG>1</FIG> more.</p><p>After.</p>",
        "published": "10.1039/D0LC01061H",
        "server": "biorxiv",
    }
    item.update(changes)
    return item


def _preprint_body(*items: dict[str, Any], status: str = "ok") -> bytes:
    return _json_body({"messages": [{"status": status}], "collection": list(items)})


def test_biorxiv_picks_highest_version_and_cleans_abstract() -> None:
    body = _preprint_body(
        _preprint_item(title="Old version", version="2", authors="Someone"),
        _preprint_item(version="3", authors="Lovelace, A; Turing, A; The Group"),
    )
    client, calls = _client(lambda _: body)

    record = BioRxivSource(client)._fetch_batch([SourceId("doi", "10.1101/2020.01.02.123456")])[
        "doi:10.1101/2020.01.02.123456"
    ]

    assert record.source == "biorxiv"
    assert record.source_id == "10.1101/2020.01.02.123456"
    assert record.title == "A BioRxiv Paper"
    assert record.authors == ("Lovelace, A", "Turing, A", "The Group")
    assert record.year == 2020
    assert record.published_at == "2020-01-02"
    assert record.abstract == "Intro"
    assert record.license == "cc_by"
    assert record.doi == "10.1101/2020.01.02.123456"
    assert record.full_text_url == ""
    assert record.full_text_kind == ""
    assert record.retraction_notices == ()
    assert record.correction_notices == ()
    assert record.concern_notices == ()
    assert record.source_url == calls[0].url
    assert record.raw_sha256 == _sha(body)
    assert record.retrieved_at == AT


@pytest.mark.parametrize(
    ("adapter_class", "server"),
    [(BioRxivSource, "biorxiv"), (MedRxivSource, "medrxiv")],
)
def test_preprint_servers_use_one_quoted_request_per_doi(
    adapter_class: type[BioRxivSource], server: str
) -> None:
    def responder(request: HttpRequest) -> bytes:
        doi = "10.1101/a" if "10.1101%2Fa" in request.url else "10.1101/b"
        return _preprint_body(_preprint_item(doi=doi, version="1", server=server))

    client, calls = _client(responder)

    records = adapter_class(client)._fetch_batch(
        [SourceId("doi", "10.1101/a"), SourceId("doi", "10.1101/b"), SourceId("pmid", "42")]
    )

    assert len(calls) == 2
    assert all(
        call.url.startswith(f"https://api.biorxiv.org/details/{server}/10.1101%2F")
        for call in calls
    )
    assert set(records) == {"doi:10.1101/a", "doi:10.1101/b"}
    assert records["doi:10.1101/a"].source == server
    assert records["doi:10.1101/a"].source_url == calls[0].url


def test_preprint_empty_collection_is_absent_from_batch() -> None:
    client, _ = _client(lambda _: _preprint_body(status="ok"))
    assert BioRxivSource(client)._fetch_batch([SourceId("doi", "10.1101/x")]) == {}


# -- Registry and base-class outcomes -----------------------------------


def test_registry_exports_all_sources_and_build_adapter() -> None:
    assert SOURCE_NAMES == (
        "openalex",
        "crossref",
        "pubmed",
        "europepmc",
        "arxiv",
        "biorxiv",
        "medrxiv",
    )
    assert set(ADAPTERS) == set(SOURCE_NAMES)
    client, _ = _client(lambda _: b"")
    for name, adapter_class in ADAPTERS.items():
        adapter = build_adapter(name, client)
        assert isinstance(adapter, adapter_class)
        assert adapter.name == name
    with pytest.raises(ValueError) as error:
        build_adapter("unknown", client)
    for name in SOURCE_NAMES:
        assert name in str(error.value)


def test_fetch_turns_absent_items_into_not_found_outcomes() -> None:
    body = _oa_body(_oa_work(doi="https://doi.org/10.1000/a", id="https://openalex.org/WA"))
    client, _ = _client(lambda _: body)

    outcomes = OpenAlexSource(client).fetch(
        [SourceId("doi", "10.1000/a"), SourceId("doi", "10.1000/missing")], now=NOW
    )

    assert [outcome.status for outcome in outcomes] == ["ok", "not_found"]
    assert outcomes[0].record is not None
    assert outcomes[1].record is None


def test_an_adapter_does_not_request_or_cache_an_unsupported_scheme(
    tmp_path: Path,
) -> None:
    client, calls = _client(lambda _: _cr_body(_cr_message(DOI="10.1000/a")))
    cache = HttpCache(tmp_path / "cache.db")
    adapter = CrossrefSource(client, cache)

    outcomes = adapter.fetch([SourceId("pmid", "42")])

    assert outcomes[0].status == "not_found"
    assert calls == []
    assert cache.get("crossref", "pmid:42") is None


def test_openalex_a_damaged_abstract_index_yields_no_abstract() -> None:
    body = _oa_body(_oa_work(abstract_inverted_index={"A": [0], "B": [2]}))
    client, _ = _client(lambda _: body)

    record = OpenAlexSource(client)._fetch_batch([SourceId("doi", "10.1000/abc")])[
        "doi:10.1000/abc"
    ]

    assert record.abstract == ""


def test_biorxiv_a_missing_doi_does_not_discard_earlier_records() -> None:
    def responder(request: HttpRequest) -> bytes:
        if "10.1101%2Fmissing" in request.url:
            raise HttpNotFound(404, request.url)
        return _preprint_body(_preprint_item())

    client, _ = _client(responder)

    records = BioRxivSource(client)._fetch_batch(
        [SourceId("doi", "10.1101/2020.01.02.123456"), SourceId("doi", "10.1101/missing")]
    )

    assert set(records) == {"doi:10.1101/2020.01.02.123456"}
