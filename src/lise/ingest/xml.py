"""XML parsing that a hostile response cannot turn into file reads or bombs.

The standard library parser expands internal entities, and an XML document from
a scholarly API is still an untrusted document: a compromised or malicious
endpoint must not be able to make lise read local files or allocate unbounded
memory. Every XML document is therefore screened with expat first, which refuses
entity declarations and external entity references, and only then parsed into a
tree. A bare public DOCTYPE is allowed because PubMed and PMC ship one.

Text extraction is deliberately dumb: flatten markup, unescape the five XML
entities, collapse whitespace. Nothing here guesses structure; structure is the
JATS normalizer's job.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from xml.parsers import expat

__all__ = [
    "MAX_XML_BYTES",
    "local_name",
    "parse_xml",
    "strip_markup",
    "text_of",
]

MAX_XML_BYTES = 8 * 1024 * 1024
_TAG = re.compile(r"<[^>]*>")
_BLOCK_TAG = re.compile(
    r"</?(?:[a-z][a-z0-9-]*:)?(?:p|div|br|li|ul|ol|tr|td|th|table|section|sec|title|"
    r"abstract|h[1-6])\b[^>]*>",
    re.IGNORECASE,
)


def parse_xml(raw: bytes) -> ET.Element:
    """Parse an untrusted XML document, refusing entity tricks and huge input."""
    if len(raw) > MAX_XML_BYTES:
        raise ValueError(f"XML input is larger than {MAX_XML_BYTES} bytes")
    _screen(raw)
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError(f"malformed XML: {exc}") from exc


def _screen(raw: bytes) -> None:
    """Reject DTD internal subsets, entity declarations and external entities."""
    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def start_doctype(name: str, sysid: str | None, pubid: str | None, subset: int) -> None:
        if subset:
            raise ValueError("XML with an internal DTD subset is refused")

    def entity_decl(
        name: str,
        is_parameter_entity: int,
        value: str | None,
        base: str | None,
        system_id: str | None,
        public_id: str | None,
        notation_name: str | None,
    ) -> None:
        raise ValueError("XML entity declarations are refused")

    def external_entity(
        context: str, base: str | None, system_id: str | None, public_id: str | None
    ) -> int:
        raise ValueError("external XML entities are refused")

    parser.StartDoctypeDeclHandler = start_doctype
    parser.EntityDeclHandler = entity_decl
    parser.ExternalEntityRefHandler = external_entity
    try:
        parser.Parse(raw, True)
    except expat.ExpatError as exc:
        raise ValueError(f"malformed XML: {exc}") from exc


def local_name(tag: object) -> str:
    """The tag without its namespace, or an empty string for non-tag nodes."""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def text_of(element: ET.Element | None) -> str:
    """All descendant text of an element, whitespace-collapsed."""
    if element is None:
        return ""
    return " ".join("".join(element.itertext()).split())


def strip_markup(text: str) -> str:
    """Flatten an HTML/JATS fragment (abstracts often arrive as markup)."""
    if not text:
        return ""
    spaced = _BLOCK_TAG.sub(" ", text)
    flattened = _TAG.sub("", spaced)
    return " ".join(html.unescape(flattened).split())
