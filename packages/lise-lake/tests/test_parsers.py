"""Normalizers: tables, LaTeX and external PDF output must map to real bytes."""

from __future__ import annotations

import io
import json
import tarfile

import pytest

from lise.artifacts import check_quote
from lise.ingest.offsets import OffsetMap
from lise.ingest.pipeline import ParsedFullText
from lise_lake.parsers import (
    ArxivLatexParser,
    PdfExternalAdapter,
    StructuredTableNormalizer,
    verify_offset_map,
)

JATS = (
    "<article><body>"
    '<table-wrap id="t1"><label>Table 2</label>'
    "<caption><p>Effect of the diet on tumour volume.</p></caption>"
    "<table><thead><tr><th>Group</th><th>Day</th><th>Volume</th></tr></thead>"
    "<tbody><tr><th>KD</th><td>21</td><td>140 ± 22 mm3</td></tr></tbody>"
    "</table></table-wrap>"
    "</body></article>"
).encode()


def test_tables_become_self_contained_lines() -> None:
    parsed = StructuredTableNormalizer().normalize_jats_tables(JATS)
    assert "[Table 2]" in parsed.text
    assert "Group: KD | Day: 21 | Volume: 140 ± 22 mm3" in parsed.text
    offset_map = OffsetMap.from_json(json.dumps(parsed.offset_map))
    assert offset_map.normalizer == "lise.tables/1"
    assert offset_map.chars == len(parsed.text)
    assert [block.locator for block in offset_map.blocks] == ["Table 2"]
    verify_offset_map(JATS, parsed)


def test_table_values_keep_exact_raw_spans() -> None:
    parsed = StructuredTableNormalizer().normalize_jats_tables(JATS)
    offset_map = OffsetMap.from_json(json.dumps(parsed.offset_map))
    start = parsed.text.index("140 ± 22 mm3")
    exact_runs = [
        run
        for run in offset_map.runs
        if run.exact and run.start == start and run.end == start + len("140 ± 22 mm3")
    ]
    assert exact_runs, [run for run in offset_map.runs if run.exact]
    run = exact_runs[0]
    assert JATS[run.raw_start : run.raw_end].decode("utf-8") == "140 ± 22 mm3"


def test_one_byte_shift_is_refused() -> None:
    parsed = StructuredTableNormalizer().normalize_jats_tables(JATS)
    start = parsed.text.index("140 ± 22 mm3")
    assert check_quote(parsed.text, (start, start + 3), "140") is None
    assert check_quote(parsed.text, (start + 1, start + 4), "140") is not None
    data = json.loads(json.dumps(parsed.offset_map))
    for run in data["runs"]:
        if run["start"] == start and run["exact"]:
            run["raw_start"] += 1
            break
    tampered = ParsedFullText(text=parsed.text, offset_map=data)
    with pytest.raises(ValueError, match="exact span"):
        verify_offset_map(JATS, tampered)


def test_latex_archive_becomes_text_with_a_map() -> None:
    source = (
        b"\\section{Results}\n"
        b"The ketogenic diet reduced volume by 48\\% in mice.\n"
        b"% a comment line\n"
    )
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("main.tex")
        info.size = len(source)
        archive.addfile(info, io.BytesIO(source))
    parsed = ArxivLatexParser().parse_archive(buffer.getvalue())
    assert "Results" in parsed.text
    assert "ketogenic diet reduced volume by 48% in mice" in parsed.text
    assert "%" in parsed.text
    offset_map = OffsetMap.from_json(json.dumps(parsed.offset_map))
    assert offset_map.normalizer == "lise.latex/1"
    verify_offset_map(source, parsed)


def test_grobid_tei_becomes_paragraph_blocks() -> None:
    tei = (
        "<TEI><text><body><div>"
        "<p>The first paragraph of the article.</p>"
        "<p>The second paragraph names the outcome.</p>"
        "</div></body></text></TEI>"
    ).encode()
    parsed = PdfExternalAdapter().from_grobid_tei(tei)
    assert "first paragraph" in parsed.text and "second paragraph" in parsed.text
    offset_map = OffsetMap.from_json(json.dumps(parsed.offset_map))
    assert [block.kind for block in offset_map.blocks] == ["paragraph", "paragraph"]
    assert offset_map.normalizer == "lise.external/1"
    verify_offset_map(tei, parsed)


def test_docling_json_becomes_text() -> None:
    payload = json.dumps(
        {"texts": [{"text": "Docling first text."}, {"text": "Docling second text."}]}
    ).encode()
    parsed = PdfExternalAdapter().from_docling_json(payload)
    assert "Docling first text." in parsed.text
    assert "Docling second text." in parsed.text
    verify_offset_map(payload, parsed)


def test_unknown_normalizer_is_still_refused() -> None:
    parsed = StructuredTableNormalizer().normalize_jats_tables(JATS)
    data = json.loads(json.dumps(parsed.offset_map))
    data["normalizer"] = "lise.ocr/1"
    with pytest.raises(ValueError, match="normalizer"):
        OffsetMap.from_json(json.dumps(data))
