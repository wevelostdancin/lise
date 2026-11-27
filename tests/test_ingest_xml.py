"""Safe XML parsing and plain-text extraction shared by the source adapters."""

from __future__ import annotations

import pytest

from lise.ingest.xml import MAX_XML_BYTES, local_name, parse_xml, strip_markup, text_of

_ARTICLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE article PUBLIC "-//NLM//DTD JATS (Z39.96) Journal Archiving v1.4//EN"
  "JATS-archivearticle1-4.dtd">
<article><front><title-group><article-title>Title &amp; more</article-title></title-group></front>
<body><p>Hello <italic>world</italic>.</p></body></article>"""


def test_parses_xml_with_a_public_doctype_and_entities() -> None:
    root = parse_xml(_ARTICLE)

    assert root.tag == "article"
    assert text_of(root.find("front/title-group/article-title")) == "Title & more"


def test_rejects_an_internal_dtd_subset() -> None:
    hostile = b'<!DOCTYPE x [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]><x>&lol2;</x>'

    with pytest.raises(ValueError, match="DTD"):
        parse_xml(hostile)


def test_rejects_an_external_entity_reference() -> None:
    hostile = b'<!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><x>&xxe;</x>'

    with pytest.raises(ValueError):
        parse_xml(hostile)


def test_rejects_malformed_xml() -> None:
    with pytest.raises(ValueError):
        parse_xml(b"<x><y></x>")


def test_rejects_non_utf8_bytes() -> None:
    with pytest.raises(ValueError):
        parse_xml(b"<x>caf\xe9</x>")


def test_rejects_input_above_the_byte_limit() -> None:
    with pytest.raises(ValueError, match="larger"):
        parse_xml(b"<x>" + b"a" * MAX_XML_BYTES + b"</x>")


def test_local_name_strips_namespaces() -> None:
    assert local_name("{http://www.w3.org/2005/Atom}entry") == "entry"
    assert local_name("entry") == "entry"


def test_text_of_collapses_whitespace() -> None:
    root = parse_xml(b"<x><p>a  <b>b</b>\n c</p></x>")

    assert text_of(root.find("p")) == "a b c"


def test_strip_markup_separates_namespaced_block_tags() -> None:
    assert strip_markup("<jats:p>First.</jats:p><jats:p>Second.</jats:p>") == ("First. Second.")


def test_strip_markup_flattens_html_fragments() -> None:
    assert strip_markup("<h4>Background</h4>We  studied &amp; found <i>this</i>.") == (
        "Background We studied & found this."
    )
