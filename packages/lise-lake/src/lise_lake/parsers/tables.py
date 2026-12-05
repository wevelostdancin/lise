"""JATS tables as self-contained lines, with exact source spans."""

from __future__ import annotations

from xml.etree import ElementTree

from lise.ingest.pipeline import ParsedFullText

from lise_lake.parsers.common import SpanBuilder, build_offset_map

__all__ = ["NORMALIZER", "StructuredTableNormalizer"]

NORMALIZER = "lise.tables/1"


def _text(element: ElementTree.Element | None) -> str:
    if element is None:
        return ""
    return " ".join("".join(element.itertext()).split())


class StructuredTableNormalizer:
    """Turn JATS table markup into rows a reader can cite without the page."""

    def normalize_jats_tables(self, xml_bytes: bytes) -> ParsedFullText:
        """Compose one line per data row: label, column headers, row header, value.

        Every emitted cell value keeps an exact raw span in the source XML, so
        a quote taken from the line can be checked back against the bytes.
        """
        root = ElementTree.fromstring(xml_bytes)
        builder = SpanBuilder(xml_bytes)
        for index, table in enumerate(root.iter("table-wrap")):
            if builder.parts:
                builder.parts.append("\n")
                builder.length += 1
            table_start = builder.length
            label = _text(table.find("label")) or f"Table {index + 1}"
            caption = _text(table.find("caption"))
            start, _end = builder.emit(f"[{label}] {caption}".rstrip())
            if caption:
                builder.value_run(start, caption)
            headers = [_text(cell) for cell in table.findall(".//thead/tr/th")]
            for row in table.findall(".//tbody/tr"):
                row_headers = [_text(cell) for cell in row.findall("th")]
                values = [_text(cell) for cell in row.findall("td")]
                pieces: list[str] = []
                if row_headers:
                    pieces.append("Group: " + " / ".join(row_headers))
                # The row header occupies the first column, so its column title
                # is the corner cell the data values never use.
                cell_headers = headers[1:] if row_headers else headers
                for cell_index, value in enumerate(values):
                    header = (
                        cell_headers[cell_index]
                        if cell_index < len(cell_headers)
                        else f"Column {cell_index + 1}"
                    )
                    pieces.append(f"{header}: {value}")
                if not pieces:
                    continue
                line_start, _line_end = builder.emit(f"[{label}] " + " | ".join(pieces))
                for value in [*row_headers, *values]:
                    builder.value_run(line_start, value)
            builder.block(label, "table", table_start, builder.length)
        text = builder.text()
        return ParsedFullText(
            text=text,
            offset_map=build_offset_map(
                raw=xml_bytes,
                text=text,
                normalizer=NORMALIZER,
                runs=builder.runs,
                blocks=builder.blocks,
            ),
        )
