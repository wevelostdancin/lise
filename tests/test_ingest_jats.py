"""End-to-end tests for JATS normalisation and its provenance offset map."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from pathlib import Path

import pytest

from lise.ingest.errors import SourceError
from lise.ingest.jats import MAX_JATS_BYTES, JatsMetadata, parse_jats
from lise.ingest.offsets import NORMALIZER, SCHEMA, OffsetMap

RAW = (Path(__file__).parent / "fixtures" / "jats_article.xml").read_bytes()

EXPECTED_BLOCKS = (
    ("title", "title", "Rho kinase & phagocytosis in RPE cells"),
    ("abstract/sec:background/title", "title", "Background"),
    ("abstract/sec:background/p:1", "abstract", "Background text with NBSP."),
    ("abstract/p:1", "abstract", "We tested ROCK inhibition in vitro."),
    ("sec:materials-methods/title", "title", "Materials and Methods"),
    ("sec:materials-methods/p:1", "p", "Cells were cultured at 37°C with extra spaces."),
    ("sec:materials-methods/p:2", "p", "Dose was 102 mg and H2O was p<0.05."),
    ("sec:materials-methods/sec:1/title", "title", "Subsection"),
    ("sec:materials-methods/sec:1/p:1", "p", "First paragraph of subsection."),
    ("sec:materials-methods/sec:1/p:2", "p", "We used [formula] here."),
    ("sec:materials-methods/sec:1/p:3", "p", "[formula]"),
    ("fig:F1/caption", "fig-caption", "Figure 1. Cells after treatment; see Figure 2."),
    ("table:T1/caption", "table-caption", "Table 1. Measured values."),
    ("table:T1/row:1/col:1", "table-row", "Group"),
    ("table:T1/row:1/col:2", "table-row", "Value"),
    ("table:T1/row:2/col:1", "table-row", "Control"),
    ("table:T1/row:2/col:2", "table-row", "1.0"),
    ("table:T1/row:3/col:1", "table-row", "Treated"),
    ("table:T1/row:3/col:2", "table-row", "2.0"),
    ("sec:materials-methods/sec:1/list-item:1", "list-item", "First item."),
    ("sec:materials-methods/sec:1/list-item:2", "list-item", "Second item with a link."),
    ("sec:results/title", "title", "Results"),
    ("sec:results/p:1", "p", "Inhibition raised phagocytosis."),
    ("sec:results/p:2", "p", "Line one line two with spaces and α beta."),
)

EXPECTED_TEXT = "\n\n".join(
    [
        "Rho kinase & phagocytosis in RPE cells",
        "Background",
        "Background text with NBSP.",
        "We tested ROCK inhibition in vitro.",
        "Materials and Methods",
        "Cells were cultured at 37°C with extra spaces.",
        "Dose was 102 mg and H2O was p<0.05.",
        "Subsection",
        "First paragraph of subsection.",
        "We used [formula] here.",
        "[formula]",
        "Figure 1. Cells after treatment; see Figure 2.",
        "Table 1. Measured values.",
        "Group\tValue\nControl\t1.0\nTreated\t2.0",
        "First item.",
        "Second item with a link.",
        "Results",
        "Inhibition raised phagocytosis.",
        "Line one line two with spaces and α beta.",
    ]
)


def test_fixture_metadata_is_extracted_exactly() -> None:
    assert parse_jats(RAW).metadata == JatsMetadata(
        title="Rho kinase & phagocytosis in RPE cells",
        authors=("Doe J A", "Roe J"),
        abstract="Background\n\nBackground text with NBSP.\n\nWe tested ROCK inhibition in vitro.",
        journal="Journal of Test Science",
        doi="10.1000/jats.test",
        pmid="12345678",
        pmcid="PMC1234567",
        published_at="2024-03-07",
        license="https://creativecommons.org/licenses/by/4.0/",
    )


def test_fixture_text_is_the_exact_expected_string() -> None:
    assert parse_jats(RAW).text == EXPECTED_TEXT


def test_blocks_are_ordered_non_overlapping_and_have_exact_slices() -> None:
    full = parse_jats(RAW)
    assert [
        (block.locator, block.kind, full.text[block.start : block.end])
        for block in full.offset_map.blocks
    ] == list(EXPECTED_BLOCKS)

    cursor = 0
    for block in full.offset_map.blocks:
        assert block.start >= cursor
        assert block.end > block.start
        assert 0 <= block.raw_start < block.raw_end <= len(RAW)
        cursor = block.end


def test_offset_map_carries_the_identity_of_both_inputs() -> None:
    full = parse_jats(RAW)
    offset_map = full.offset_map
    assert offset_map.schema == SCHEMA
    assert offset_map.normalizer == NORMALIZER
    assert offset_map.unicode_version == unicodedata.unidata_version
    assert offset_map.raw_sha256 == hashlib.sha256(RAW).hexdigest()
    assert offset_map.text_sha256 == hashlib.sha256(full.text.encode("utf-8")).hexdigest()
    assert offset_map.chars == len(full.text)
    assert offset_map.runs and all(isinstance(run.raw_end, int) for run in offset_map.runs)


ENTITIES = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    "<article><front><article-meta><article-title>T</article-title></article-meta></front>"
    "<body><sec><p>A &amp; B &lt; C &#x3b1; and x\u00a0y."
    "  Many   spaces and\r\nCRLF and 10<sup>2</sup> and H<sub>2</sub>O."
    ' <inline-formula><mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML">'
    "<mml:mi>k</mml:mi></mml:math></inline-formula></p></sec></body></article>"
).encode("utf-8")


def test_entities_unicode_whitespace_and_inline_markup_are_normalised() -> None:
    full = parse_jats(ENTITIES)
    assert full.text == (
        "T\n\nA & B < C α and x y. Many spaces and CRLF and 102 and H2O. [formula]"
    )


def test_formula_token_is_a_non_exact_run() -> None:
    full = parse_jats(ENTITIES)
    start = full.text.index("[formula]")
    runs = [run for run in full.offset_map.runs if run.start <= start < run.end]
    assert len(runs) == 1
    assert runs[0].exact is False
    assert full.offset_map.raw_span(start, start + len("[formula]")) is None


def test_excluded_content_and_metadata_only_text_are_absent() -> None:
    text = parse_jats(RAW).text
    for absent in (
        "Acknowledgments",
        "Thanks to nobody",
        "References",
        "Ref one.",
        "Supplement.",
        "Affiliation that must not appear",
        "License paragraph",
        "Journal of Test Science",
        "ignored keyword",
    ):
        assert absent not in text


def test_thin_space_is_collapsed_like_any_other_space() -> None:
    """A real article writes "P thin-space = thin-space 0.167".

    The contract lists thin space among the spaces that collapse to one; a
    quote typed with ordinary spaces must still read at the same offsets.
    """
    raw = (
        b"<article><front><article-meta><title-group>"
        b"<article-title>Thin space</article-title></title-group>"
        b"</article-meta></front><body><p>P&#8201;=&#8201;0.167 and 1&#8201;h.</p>"
        b"</body></article>"
    )

    document = parse_jats(raw)

    assert "P = 0.167 and 1 h." in document.text
    assert "\u2009" not in document.text


def test_back_matter_carried_as_a_body_section_is_not_evidence() -> None:
    """A publisher may put acknowledgements in the body; the category decides.

    Europe PMC encodes the same article with `<sec sec-type="ack">` inside
    `<body>` where PMC's own XML uses `<ack>` under `<back>`. Trusting the
    element name alone made the canonical text depend on the fetch route.
    """
    raw = (
        b"<article><front><article-meta><title-group>"
        b"<article-title>Route independent</article-title></title-group>"
        b"</article-meta></front><body>"
        b'<sec sec-type="results"><title>Results</title><p>Finding.</p></sec>'
        b'<sec sec-type="ack"><title>Acknowledgements</title><p>Thanks.</p></sec>'
        b'<sec sec-type="kwd-group"><p>Keywords: x, y</p></sec>'
        b'<sec sec-type="contrib-info"><title>Contributor Information</title>'
        b"<p>Who.</p></sec>"
        b"</body></article>"
    )

    document = parse_jats(raw)

    assert "Finding." in document.text
    assert "Thanks." not in document.text
    assert "Keywords" not in document.text
    assert "Who." not in document.text


def test_back_matter_is_absent_including_its_titles() -> None:
    """A section title without its paragraph is noise, not evidence.

    Back matter is excluded by policy; before, its titles still reached the
    canonical text because a title inside any <sec> was emitted, so an article
    ended with a list of headings whose bodies had been dropped.
    """
    raw = (
        b"<article><front><article-meta><title-group>"
        b"<article-title>Back matter</article-title></title-group>"
        b"</article-meta></front><body><p>Finding.</p></body><back>"
        b"<ack><title>Acknowledgements</title><p>Thanks.</p></ack>"
        b'<sec sec-type="data-availability"><title>Data availability</title>'
        b"<p>Data on request.</p></sec></back></article>"
    )

    document = parse_jats(raw)

    assert "Finding." in document.text
    assert "Data availability" not in document.text
    assert "Data on request." not in document.text
    assert "Thanks." not in document.text


def test_raw_span_is_exact_for_a_plain_ascii_quote() -> None:
    full = parse_jats(RAW)
    quote = "Inhibition raised phagocytosis."
    start = full.text.index(quote)
    span = full.offset_map.raw_span(start, start + len(quote))
    assert span is not None
    assert RAW[span[0] : span[1]].decode("utf-8") == quote


def test_raw_span_refuses_a_span_crossing_a_non_exact_run() -> None:
    full = parse_jats(RAW)
    quote = "kinase & phagocytosis"
    start = full.text.index(quote)
    assert full.offset_map.raw_span(start, start + len(quote)) is None
    assert full.offset_map.raw_span(start, full.text.index("RPE")) is None


def test_raw_span_maps_multibyte_chars_without_guessing() -> None:
    raw = "<article><body><p>café αβ γ</p></body></article>".encode()
    full = parse_jats(raw)
    quote = "café αβ γ"
    start = full.text.index(quote)
    span = full.offset_map.raw_span(start, start + len(quote))
    assert span is not None
    assert raw[span[0] : span[1]].decode("utf-8") == quote
    assert full.offset_map.raw_span(start, start) == (span[0], span[0])
    assert full.offset_map.raw_span(start, start + 5) is None


def test_block_at_returns_the_paragraph_not_the_section() -> None:
    full = parse_jats(RAW)
    quote = "Inhibition raised phagocytosis."
    start = full.text.index(quote)
    block = full.offset_map.block_at(start, start + len(quote))
    assert block is not None
    assert (block.locator, block.kind) == ("sec:results/p:1", "p")
    assert full.offset_map.block_at(-1, 5) is None
    assert full.offset_map.block_at(len(full.text), len(full.text) + 1) is None


def test_parsing_is_deterministic_and_the_map_round_trips() -> None:
    first = parse_jats(RAW)
    second = parse_jats(RAW)
    payload = first.offset_map.to_json()
    assert first.text == second.text
    assert payload == second.offset_map.to_json()
    assert first.offset_map.text_sha256 == second.offset_map.text_sha256
    assert OffsetMap.from_json(payload) == first.offset_map
    assert json.loads(payload)["schema"] == SCHEMA


def test_from_json_rejects_a_wrong_schema_and_unknown_keys() -> None:
    offset_map = parse_jats(RAW).offset_map
    payload = json.loads(offset_map.to_json())
    payload["schema"] = "lise.fulltext/2"
    with pytest.raises(ValueError, match="schema"):
        OffsetMap.from_json(json.dumps(payload))

    payload = json.loads(offset_map.to_json())
    payload["surprise"] = 1
    with pytest.raises(ValueError, match="unknown key"):
        OffsetMap.from_json(json.dumps(payload))


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (b'<!DOCTYPE article [<!ENTITY x "boom">]><article/>', "internal subset"),
        (b'<!DOCTYPE article [<!ENTITY % p "boom">]><article/>', "internal subset"),
        (
            b'<!DOCTYPE article [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
            b"<article><p>&x;</p></article>",
            "internal subset",
        ),
        (b"<article><p>unclosed</article>", "malformed XML at line"),
        (b"<article><p>\xff</p></article>", "not valid UTF-8"),
        (
            b'<?xml version="1.0" encoding="windows-1251"?><article/>',
            "declared encoding",
        ),
        (b"x" * (MAX_JATS_BYTES + 1), "larger than"),
    ],
)
def test_invalid_input_raises_a_stable_source_error(raw: bytes, reason: str) -> None:
    with pytest.raises(SourceError) as caught:
        parse_jats(raw)
    assert caught.value.source == "jats"
    assert reason in caught.value.reason
    for leaked in ("mismatched tag", "not well-formed", "no element found", "Traceback"):
        assert leaked not in str(caught.value)


def test_utf8_bom_is_tolerated_without_losing_raw_offsets() -> None:
    raw = b"\xef\xbb\xbf" + (
        b"<article><front><article-meta><article-title>BOM title</article-title>"
        b"</article-meta></front></article>"
    )
    full = parse_jats(raw)
    assert full.metadata.title == "BOM title"
    assert full.text == "BOM title"
    span = full.offset_map.raw_span(0, len("BOM title"))
    assert span is not None
    assert raw[span[0] : span[1]].decode("utf-8") == "BOM title"
    assert full.offset_map.raw_sha256 == hashlib.sha256(raw).hexdigest()


FRONT_ONLY = (
    b'<?xml version="1.0" encoding="utf-8"?><article><front><article-meta>'
    b"<article-title>Only a title</article-title>"
    b"<abstract><p>Only an abstract.</p></abstract>"
    b"</article-meta></front></article>"
)


def test_front_only_jats_still_yields_title_and_abstract() -> None:
    full = parse_jats(FRONT_ONLY)
    assert full.text == "Only a title\n\nOnly an abstract."
    assert [block.locator for block in full.offset_map.blocks] == ["title", "abstract/p:1"]
    assert full.metadata.journal == ""
    assert full.metadata.doi is None
    assert full.metadata.published_at == ""


def test_empty_article_is_a_valid_empty_artifact() -> None:
    full = parse_jats(b"<article/>")
    assert full.text == ""
    assert full.offset_map.blocks == ()
    assert full.offset_map.runs == ()
    assert full.offset_map.chars == 0


def test_repeated_section_slugs_get_distinct_locators() -> None:
    raw = (
        b"<article><body>"
        b'<sec sec-type="results"><p>One.</p></sec>'
        b'<sec sec-type="results"><p>Two.</p></sec>'
        b"</body></article>"
    )

    document = parse_jats(raw)

    assert [block.locator for block in document.offset_map.blocks] == [
        "sec:results/p:1",
        "sec:results-2/p:1",
    ]


def test_unicode_composition_is_not_reported_as_an_exact_run() -> None:
    raw = (
        '<article><body><sec sec-type="results"><p>Cafe\u0301 results.</p></sec></body></article>'
    ).encode()

    document = parse_jats(raw)

    assert document.text == "Caf\u00e9 results."
    assert document.offset_map.runs[0].exact is False
    assert document.offset_map.raw_span(0, len(document.text)) is None


def test_a_caption_title_stays_inside_its_caption() -> None:
    raw = (
        b'<article><body><sec sec-type="results"><title>Results</title>'
        b'<fig id="F1"><label>Fig. 1.</label><caption><title>Caption title.</title>'
        b"<p>Caption body.</p></caption></fig></sec></body></article>"
    )

    document = parse_jats(raw)

    assert [block.locator for block in document.offset_map.blocks] == [
        "sec:results/title",
        "fig:F1/caption",
    ]
    assert document.text == "Results\n\nFig. 1.Caption title.Caption body."


def test_a_preformat_ocr_body_is_kept_as_text() -> None:
    raw = (
        b"<article><front><article-meta><title-group><article-title>Old case</article-title>"
        b"</title-group><pub-date><year>1867</year></pub-date></article-meta></front>"
        b'<body><preformat preformat-type="pmc-ocr-text">A long OCR body that must survive '
        b"the parser because historical articles have no paragraphs at all.</preformat></body>"
        b"</article>"
    )

    document = parse_jats(raw)

    assert "A long OCR body" in document.text
