"""arXiv LaTeX archives into canonical text with a source map."""

from __future__ import annotations

import io
import re
import tarfile

from lise.ingest.pipeline import ParsedFullText
from lise_lake.parsers.common import SpanBuilder, build_offset_map

__all__ = ["NORMALIZER", "ArxivLatexParser"]

NORMALIZER = "lise.latex/1"

_COMMAND = re.compile(r"\\[a-zA-Z@]+\*?(\[[^\]]*\])?(\{[^{}]*\})?")
_SECTION = re.compile(r"\\(?:sub)*section\*?\{([^{}]*)\}")
_PROTECTED = (("\\%", "%"), ("\\&", "&"), ("\\_", "_"), ("\\#", "#"))


def _without_comment(line: str) -> str:
    """Cut at a percent escaped by an even number of backslashes."""
    for index, char in enumerate(line):
        if char != "%":
            continue
        slashes = 0
        back = index - 1
        while back >= 0 and line[back] == "\\":
            slashes += 1
            back -= 1
        if slashes % 2 == 0:
            return line[:index]
    return line


def _clean(line: str) -> str:
    # A comment starts at a percent escaped by an even number of backslashes;
    # the escaped literals survive because the comment is cut first.
    text = _without_comment(line)
    # A section title is the one command whose argument is prose.
    text = _SECTION.sub(r"\1 ", text)
    for escaped, literal in _PROTECTED:
        text = text.replace(escaped, literal)
    text = _COMMAND.sub(" ", text)
    text = _COMMAND.sub(" ", text)  # a second pass strips nested command arguments
    text = text.replace("\\\\", " ").replace("{", " ").replace("}", " ")
    text = text.replace("$", " ").replace("~", " ")
    return " ".join(text.split())


class ArxivLatexParser:
    """Read a source tarball and emit its prose deterministically."""

    def parse_archive(self, tar_gz_bytes: bytes) -> ParsedFullText:
        """Concatenate the .tex members in name order and clean each line."""
        sources: list[tuple[str, bytes]] = []
        with tarfile.open(fileobj=io.BytesIO(tar_gz_bytes), mode="r:gz") as archive:
            for member in sorted(archive.getmembers(), key=lambda item: item.name):
                if not member.isfile() or not member.name.lower().endswith(".tex"):
                    continue
                handle = archive.extractfile(member)
                if handle is not None:
                    sources.append((member.name, handle.read()))
        raw = b"".join(data for _name, data in sources)
        builder = SpanBuilder(raw)
        for name, data in sources:
            if builder.parts:
                builder.parts.append("\n")
                builder.length += 1
            file_start = builder.length
            for line in data.decode("utf-8", errors="replace").splitlines():
                cleaned = _clean(line)
                if cleaned:
                    line_start, _line_end = builder.emit(cleaned)
                    if cleaned == line:
                        builder.value_run(line_start, cleaned)
            builder.block(name, "section", file_start, builder.length)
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
