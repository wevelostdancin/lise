"""External PDF parsers into a valid OffsetMap, without shipping an OCR."""

from __future__ import annotations

import json
from typing import Any
from xml.etree import ElementTree

from lise.ingest.pipeline import ParsedFullText
from lise.models import ValidationError
from lise_lake.parsers.common import SpanBuilder, build_offset_map

__all__ = ["NORMALIZER", "PdfExternalAdapter"]

NORMALIZER = "lise.external/1"


def _paragraph(element: ElementTree.Element) -> str:
    return " ".join("".join(element.itertext()).split())


def _collect_texts(node: Any) -> list[str]:
    found: list[str] = []
    if isinstance(node, dict):
        for key, child in node.items():
            if key == "text" and isinstance(child, str):
                if child.strip():
                    found.append(" ".join(child.split()))
            else:
                # A nested "text" object (Docling sometimes nests it) is walked
                # like any other container instead of being dropped.
                found.extend(_collect_texts(child))
    elif isinstance(node, list):
        for child in node:
            found.extend(_collect_texts(child))
    return found


class PdfExternalAdapter:
    """Accept GROBID TEI or Docling JSON and produce the platform's OffsetMap."""

    def from_grobid_tei(self, tei_bytes: bytes) -> ParsedFullText:
        """One block per TEI paragraph, in document order."""
        root = ElementTree.fromstring(tei_bytes)
        builder = SpanBuilder(tei_bytes)
        for index, paragraph in enumerate(root.iter("p"), start=1):
            text = _paragraph(paragraph)
            if not text:
                continue
            start, end = builder.emit(text)
            builder.value_run(start, text)
            builder.block(f"p{index}", "paragraph", start, end)
        return self._result(tei_bytes, builder)

    def from_docling_json(self, json_bytes: bytes) -> ParsedFullText:
        """Every text node of a Docling export, in document order."""
        try:
            data = json.loads(json_bytes)
        except ValueError as exc:
            raise ValidationError(f"docling export is not JSON: {exc}") from exc
        builder = SpanBuilder(json_bytes)
        for index, text in enumerate(_collect_texts(data), start=1):
            start, end = builder.emit(text)
            builder.value_run(start, text)
            builder.block(f"text{index}", "paragraph", start, end)
        return self._result(json_bytes, builder)

    def _result(self, raw: bytes, builder: SpanBuilder) -> ParsedFullText:
        text = builder.text()
        return ParsedFullText(
            text=text,
            offset_map=build_offset_map(
                raw=raw,
                text=text,
                normalizer=NORMALIZER,
                runs=builder.runs,
                blocks=builder.blocks,
            ),
        )
