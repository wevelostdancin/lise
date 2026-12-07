"""Knowledge packs: a deterministic, verifiable archive of a checked corpus.

A pack carries the knowledge an agent has already verified - entities, their
edges, the topics that scope them - in canonical JSONL inside a tar.gz. Full
texts are not knowledge the corpus owns: an artifact travels only when its
licence allows redistribution, and the manifest counts say how many did.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from lise.artifacts import ArtifactStore, check_quote, normalize_text, sha256_of
from lise.kernel import LiseStore
from lise.models import (
    FEEDBACK_VERDICTS,
    CorpusEntity,
    ValidationError,
    canonical_entity_names,
    canonical_identifiers,
    canonical_payload,
    identity_key,
    published_day,
)
from lise.store import CorpusStore

__all__ = [
    "FORMAT_VERSION",
    "PackImportReport",
    "PackManifest",
    "PackVerification",
    "export_pack",
    "import_pack",
    "verify_pack",
]

#: The on-disk format this module writes. v3 adds feedback.jsonl and the
#: "feedback" count; v2 packs remain readable so old corpora still import.
FORMAT_VERSION = "lise.pack/3"
_READ_FORMATS = frozenset({"lise.pack/2", "lise.pack/3"})

_MANIFEST = "manifest.json"
_ENTITIES = "entities.jsonl"
_LINKS = "links.jsonl"
_TOPICS = "topics.jsonl"
_FACTS = "session_facts.jsonl"
_FEEDBACK = "feedback.jsonl"
_ROWS: tuple[str, ...] = (_ENTITIES, _LINKS, _TOPICS, _FACTS, _FEEDBACK)
_ARTIFACTS = "artifacts/"

#: A pack is a file, not a filesystem; these caps keep a hostile archive small.
_MAX_MEMBER_BYTES = 64 * 1024 * 1024
_MAX_TOTAL_BYTES = 512 * 1024 * 1024
#: A pack holds a corpus, not a filesystem: a million tiny members are an attack.
_MAX_MEMBERS = 10_000
_PAGE_SIZE = 500
#: The claim-index trigger reads the topic and the paper at insert time.
_IMPORT_KIND_ORDER = {"paper": 0, "context": 1, "claim": 2}


@dataclass(frozen=True)
class PackManifest:
    """What a pack says about itself, before anything inside is trusted."""

    format_version: str
    domain: str
    counts: Mapping[str, int]
    licenses: Mapping[str, int]
    merkle_sha256: str
    created_at: str


@dataclass(frozen=True)
class PackImportReport:
    """What one import wrote, what it found already there, and what it checked."""

    imported: Mapping[str, int]
    skipped: Mapping[str, int]
    links: int
    artifacts: int
    facts: int
    quotes_checked: int
    merkle_sha256: str
    feedback: int = 0


@dataclass(frozen=True)
class PackVerification:
    """The verdict on one archive plus the reasons it is not usable."""

    manifest: PackManifest
    valid: bool
    problems: tuple[str, ...]

    def raise_if_invalid(self) -> PackManifest:
        """Return the manifest, or refuse with every problem found."""
        if not self.valid:
            raise ValidationError("invalid knowledge pack: " + "; ".join(self.problems))
        return self.manifest


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _jsonl(rows: Sequence[Mapping[str, Any]]) -> bytes:
    return "".join(_canonical_json(row) + "\n" for row in rows).encode("utf-8")


def _merkle(entries: Mapping[str, bytes]) -> str:
    """Hash every member into one root; reordering files cannot change it."""
    leaves = [
        hashlib.sha256(f"{name}\n{hashlib.sha256(data).hexdigest()}".encode()).hexdigest()
        for name, data in sorted(entries.items())
    ]
    if not leaves:
        return hashlib.sha256(b"").hexdigest()
    while len(leaves) > 1:
        paired: list[str] = []
        for index in range(0, len(leaves), 2):
            left = leaves[index]
            right = leaves[index + 1] if index + 1 < len(leaves) else left
            paired.append(hashlib.sha256((left + right).encode()).hexdigest())
        leaves = paired
    return leaves[0]


def _write_archive(path: Path, members: Mapping[str, bytes]) -> None:
    """Write a reproducible tar.gz: fixed metadata, no wall-clock timestamps."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    with (
        open(partial, "wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w") as archive,
    ):
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            archive.addfile(info, io.BytesIO(data))
    partial.replace(path)


def _read_archive(path: Path) -> dict[str, bytes]:
    """Stream every member, refusing anything a pack never contains.

    The stream is read one member at a time (|gz): reading every header first
    would decompress the whole archive before the size caps could refuse it.
    """
    members: dict[str, bytes] = {}
    total = 0
    try:
        with tarfile.open(path, "r|gz") as archive:
            for member in archive:
                if len(members) >= _MAX_MEMBERS:
                    raise ValidationError(f"a pack carries at most {_MAX_MEMBERS} members")
                name = member.name
                pure = PurePosixPath(name)
                if not member.isfile() or pure.is_absolute() or ".." in pure.parts:
                    raise ValidationError(f"pack member {name!r} is not a regular relative file")
                if name != _MANIFEST and name not in _ROWS and not name.startswith(_ARTIFACTS):
                    raise ValidationError(f"unexpected pack member {name!r}")
                if name in members:
                    raise ValidationError(f"pack member {name!r} appears twice")
                if member.size > _MAX_MEMBER_BYTES or total + member.size > _MAX_TOTAL_BYTES:
                    raise ValidationError(f"pack member {name!r} exceeds the size budget")
                handle = archive.extractfile(member)
                if handle is None:
                    raise ValidationError(f"pack member {name!r} cannot be read")
                data = handle.read()
                if len(data) != member.size:
                    raise ValidationError(f"pack member {name!r} is truncated")
                members[name] = data
                total += len(data)
    except (tarfile.TarError, OSError) as exc:
        raise ValidationError(f"{path} is not a readable knowledge pack: {exc}") from exc
    return members


def _entities_in_scope(
    corpus: CorpusStore,
    *,
    topic_id: str | None,
    session_id: str | None,
    run_id: str | None = None,
) -> list[CorpusEntity]:
    """Page through the scope newest-first; the pack sorts by id afterwards."""
    entities: list[CorpusEntity] = []
    cursor: str | None = None
    while True:
        batch = corpus.page(
            topic_id=topic_id,
            session_id=session_id,
            run_id=run_id,
            limit=_PAGE_SIZE,
            before_id=cursor,
        )
        entities.extend(batch)
        if len(batch) < _PAGE_SIZE:
            return entities
        cursor = batch[-1].id


def _with_referenced_papers(
    corpus: CorpusStore,
    entities: Sequence[CorpusEntity],
    *,
    paper_ids: Sequence[str] = (),
) -> list[CorpusEntity]:
    """Add the papers the exported claims quote, even when they are out of scope.

    A session- or run-scoped export can hold a claim and not its paper; dropping
    the paper would import the claim without published_day and without a quote
    to verify against. The paper_ids argument names papers that belong to the
    scope even when none of their claims survived: the run read them, so the
    pack carries their bibliography.
    """
    known = {entity.id for entity in entities}
    missing: set[str] = set()
    for entity in entities:
        if entity.kind not in ("claim", "context"):
            continue
        paper_id = entity.payload.get("paper_id")
        if isinstance(paper_id, str) and paper_id and paper_id not in known:
            missing.add(paper_id)
    missing.update(str(paper_id) for paper_id in paper_ids if str(paper_id) not in known)
    joined = list(entities)
    if missing:
        joined.extend(corpus.get_many(sorted(missing)).values())
    return sorted(joined, key=lambda entity: entity.id)


def _entity_row(entity: CorpusEntity) -> dict[str, Any]:
    return {
        "id": entity.id,
        "kind": entity.kind,
        "topic_id": entity.topic_id,
        "session_id": entity.session_id,
        "created_at": entity.created_at,
        "payload": entity.payload,
    }


def _link_row(link: Any) -> dict[str, Any]:
    return {
        "src_id": link.src_id,
        "dst_id": link.dst_id,
        "rel": link.rel,
        "version": link.version,
        "confidence": link.confidence,
        "reviewer_id": link.reviewer_id,
        "run_id": link.run_id,
        "created_at": link.created_at,
        "justification": link.justification,
        "source": link.source,
        "resolve_method": link.resolve_method,
        "valid_from": link.valid_from,
        "valid_to": link.valid_to,
    }


def _shipped_artifacts(
    entities: Sequence[CorpusEntity], artifact_store: ArtifactStore | None
) -> dict[str, bytes]:
    """Carry full texts only where the licence lets them travel."""
    shipped: dict[str, bytes] = {}
    for entity in entities:
        if entity.kind != "paper" or entity.payload.get("allowed_use") != "open":
            continue
        digest = entity.payload.get("artifact_sha256")
        if not isinstance(digest, str) or not digest:
            continue
        if artifact_store is None or not artifact_store.has(digest):
            continue
        text = artifact_store.get(digest)
        if sha256_of(text) != digest:
            raise ValidationError(f"artifact {digest} does not hash to its declared digest")
        shipped[_ARTIFACTS + digest + ".txt"] = text.encode("utf-8")
    return shipped


def _facts_of_sessions(store: LiseStore, session_ids: Sequence[str]) -> list[dict[str, Any]]:
    """Read every revision of the facts of these sessions, oldest first."""
    rows: list[dict[str, Any]] = []
    ids = list(dict.fromkeys(session_ids))
    for start in range(0, len(ids), _PAGE_SIZE):
        chunk = ids[start : start + _PAGE_SIZE]
        placeholders = ", ".join("?" for _ in chunk)
        with store.locked() as conn:
            found = conn.execute(
                "SELECT session_id, kind, revision, payload, created_at FROM session_facts"
                f" WHERE session_id IN ({placeholders}) ORDER BY session_id, kind, revision",
                chunk,
            ).fetchall()
        rows.extend(
            {
                "session_id": row["session_id"],
                "kind": row["kind"],
                "revision": int(row["revision"]),
                "payload": json.loads(row["payload"]),
                "created_at": row["created_at"],
            }
            for row in found
        )
    return rows


def _topic_sessions(store: LiseStore, topic_id: str) -> list[str]:
    """Sessions whose latest topic fact points at this topic."""
    with store.locked() as conn:
        rows = conn.execute(
            "SELECT f.session_id AS session_id FROM session_facts AS f"
            " WHERE f.kind = 'topic_id'"
            " AND f.revision = (SELECT MAX(g.revision) FROM session_facts AS g"
            "                   WHERE g.session_id = f.session_id AND g.kind = f.kind)"
            " AND json_extract(f.payload, '$.topic_id') = ?",
            (topic_id,),
        ).fetchall()
    return [str(row["session_id"]) for row in rows]


def _topic_rows(
    corpus: CorpusStore, topic_id: str | None, entities: Sequence[CorpusEntity]
) -> list[dict[str, Any]]:
    """The scoped topic plus every topic the exported rows are tagged with."""
    wanted = {str(entity.topic_id) for entity in entities if entity.topic_id}
    if topic_id is not None:
        wanted.add(topic_id)
    rows: list[dict[str, Any]] = []
    for value in sorted(wanted):
        topic = corpus.get_topic(value)
        if topic is not None:
            rows.append(topic)
    return rows


def _domain_of(topic: Mapping[str, Any] | None, topics: Sequence[Mapping[str, Any]]) -> str:
    if topic is not None and topic.get("domain"):
        return str(topic["domain"])
    domains = {str(row.get("domain") or "biomed") for row in topics}
    if len(domains) == 1:
        return domains.pop()
    return "mixed" if domains else "biomed"


def export_pack(
    store: LiseStore,
    out_path: Path,
    *,
    topic_id: str | None = None,
    session_id: str | None = None,
    run_id: str | None = None,
    paper_ids: Sequence[str] = (),
    artifact_store: ArtifactStore | None = None,
) -> PackManifest:
    """Write one archive of the corpus in scope; return its manifest.

    Args:
        store: The kernel the scope is read from.
        out_path: Where the pack lands; its parent directory is created.
        topic_id: Package only this topic (and the sessions bound to it).
        session_id: Package only the entities one session attached.
        run_id: Package only the entities one run attached, plus its papers.
        paper_ids: Papers the run read even where no claim survived.
        artifact_store: Source of open-licence texts; closed ones never ship.

    Raises:
        ValidationError: An artifact that does not hash to the digest its
            paper declares.
    """
    corpus = store.corpus()
    entities = _with_referenced_papers(
        corpus,
        _entities_in_scope(corpus, topic_id=topic_id, session_id=session_id, run_id=run_id),
        paper_ids=paper_ids,
    )
    ids = {entity.id for entity in entities}
    link_rows: list[dict[str, Any]] = []
    for links in corpus.links_of_many(sorted(ids)).values():
        link_rows.extend(_link_row(link) for link in links if link.dst_id in ids)
    link_rows.sort(key=lambda row: (row["src_id"], row["dst_id"], row["rel"]))
    topics = _topic_rows(corpus, topic_id, entities)
    sessions = {str(entity.session_id) for entity in entities if entity.session_id}
    if topic_id is not None:
        sessions.update(_topic_sessions(store, topic_id))
    facts = _facts_of_sessions(store, sorted(sessions))
    artifacts = _shipped_artifacts(entities, artifact_store)
    counts: dict[str, int] = {}
    licenses: dict[str, int] = {}
    for entity in entities:
        counts[entity.kind] = counts.get(entity.kind, 0) + 1
        if entity.kind == "paper":
            license_name = str(entity.payload.get("license") or "unknown")
            licenses[license_name] = licenses.get(license_name, 0) + 1
    counts["links"] = len(link_rows)
    counts["topics"] = len(topics)
    counts["artifacts"] = len(artifacts)
    counts["session_facts"] = len(facts)
    claim_ids = [entity.id for entity in entities if entity.kind == "claim"]
    feedback = [row.as_dict() for row in store.corpus().feedback(claim_ids=claim_ids)]
    counts["feedback"] = len(feedback)
    scoped_topic = next((topic for topic in topics if topic_id == topic["id"]), None)
    members: dict[str, bytes] = {
        _ENTITIES: _jsonl([_entity_row(entity) for entity in entities]),
        _LINKS: _jsonl(link_rows),
        _TOPICS: _jsonl(topics),
        _FACTS: _jsonl(facts),
        _FEEDBACK: _jsonl(feedback),
        **artifacts,
    }
    manifest = PackManifest(
        format_version=FORMAT_VERSION,
        domain=_domain_of(scoped_topic, topics),
        counts=dict(sorted(counts.items())),
        licenses=dict(sorted(licenses.items())),
        merkle_sha256=_merkle(members),
        created_at=_now(),
    )
    members[_MANIFEST] = _canonical_json(
        {
            "format_version": manifest.format_version,
            "domain": manifest.domain,
            "counts": manifest.counts,
            "licenses": manifest.licenses,
            "merkle_sha256": manifest.merkle_sha256,
            "created_at": manifest.created_at,
        }
    ).encode("utf-8")
    _write_archive(out_path, members)
    return manifest


def _parse_manifest(data: bytes) -> PackManifest:
    try:
        raw = json.loads(data)
    except ValueError as exc:
        raise ValidationError(f"pack manifest is not JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValidationError("pack manifest is not a JSON object")
    try:
        manifest = PackManifest(
            format_version=str(raw["format_version"]),
            domain=str(raw["domain"]),
            counts={str(key): int(value) for key, value in raw["counts"].items()},
            licenses={str(key): int(value) for key, value in raw["licenses"].items()},
            merkle_sha256=str(raw["merkle_sha256"]),
            created_at=str(raw["created_at"]),
        )
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValidationError(f"pack manifest is incomplete: {exc}") from exc
    if manifest.format_version not in _READ_FORMATS:
        raise ValidationError(
            f"pack format {manifest.format_version!r} is not one of {sorted(_READ_FORMATS)}"
        )
    if len(manifest.merkle_sha256) != 64:
        raise ValidationError("pack manifest has no usable merkle root")
    return manifest


def _read_rows(
    members: Mapping[str, bytes], name: str, problems: list[str]
) -> list[dict[str, Any]]:
    """Parse canonical JSONL; a damaged line is a problem, not a dead end.

    Verification must report every way an archive is wrong, so one unreadable
    line does not hide the merkle mismatch next to it.
    """
    rows: list[dict[str, Any]] = []
    text = members.get(name, b"").decode("utf-8", errors="replace")
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            problems.append(f"{name}:{number} is blank; canonical JSONL has no blanks")
            continue
        try:
            row = json.loads(line)
        except ValueError:
            problems.append(f"{name}:{number} is not JSON")
            continue
        if not isinstance(row, dict):
            problems.append(f"{name}:{number} is not a JSON object")
            continue
        rows.append(row)
    return rows


def verify_pack(
    pack_path: Path,
    *,
    artifact_store: ArtifactStore | None = None,
    require_artifacts: bool = False,
) -> PackVerification:
    """Check an archive without importing it; content problems never raise.

    Structural damage (not a tar, unsafe member, unreadable manifest) raises
    ValidationError: there is nothing to report on. Content problems - a merkle
    mismatch, an invalid payload, a missing artifact - are collected so the
    caller sees all of them at once.
    """
    members = _read_archive(pack_path)
    return _inspect(members, artifact_store=artifact_store, require_artifacts=require_artifacts)


def _inspect(
    members: Mapping[str, bytes],
    *,
    artifact_store: ArtifactStore | None,
    require_artifacts: bool,
) -> PackVerification:
    """Verify already-read members; shared by verify_pack and import_pack."""
    if _MANIFEST not in members:
        raise ValidationError("pack has no manifest")
    manifest = _parse_manifest(members[_MANIFEST])
    problems: list[str] = []
    content = {name: data for name, data in members.items() if name != _MANIFEST}
    if _merkle(content) != manifest.merkle_sha256:
        problems.append("merkle mismatch: the archive content does not match its manifest")
    entities = _read_rows(members, _ENTITIES, problems)
    seen: set[str] = set()
    payloads: dict[str, Mapping[str, Any]] = {}
    kinds: dict[str, int] = {}
    licenses: dict[str, int] = {}
    for row in entities:
        try:
            entity_id = str(row["id"])
            kind = str(row["kind"])
            payload = row["payload"]
            if not isinstance(payload, Mapping):
                raise ValidationError("payload is not an object")
            canonical_payload(kind, payload)
        except (KeyError, TypeError, ValueError, ValidationError) as exc:
            problems.append(f"entity row is not a valid corpus record: {exc}")
            continue
        if entity_id in seen:
            problems.append(f"entity {entity_id} appears twice")
        seen.add(entity_id)
        payloads[entity_id] = payload
        kinds[kind] = kinds.get(kind, 0) + 1
        if kind == "paper":
            name = str(payload.get("license") or "unknown")
            licenses[name] = licenses.get(name, 0) + 1
    links = _read_rows(members, _LINKS, problems)
    for row in links:
        for side in ("src_id", "dst_id"):
            if str(row.get(side)) not in seen:
                problems.append(f"link {row.get('src_id')}->{row.get('dst_id')} leaves the pack")
    topics = _read_rows(members, _TOPICS, problems)
    facts = _read_rows(members, _FACTS, problems)
    valid_facts: list[Mapping[str, Any]] = []
    for row in facts:
        try:
            if int(row["revision"]) < 1:
                raise ValidationError("revision must be positive")
            if not isinstance(row["payload"], Mapping):
                raise ValidationError("payload is not an object")
            if not isinstance(row["session_id"], str) or not isinstance(row["kind"], str):
                raise ValidationError("session_id and kind must be strings")
        except (KeyError, TypeError, ValueError, ValidationError) as exc:
            problems.append(f"session fact is not a valid record: {exc}")
            continue
        valid_facts.append(row)
    feedback = _read_rows(members, _FEEDBACK, problems)
    valid_feedback: list[Mapping[str, Any]] = []
    feedback_ids: set[str] = set()
    for row in feedback:
        try:
            verdict = row["verdict"]
            if verdict not in FEEDBACK_VERDICTS:
                raise ValidationError(f"unknown verdict {verdict!r}")
            if not isinstance(row["id"], str) or not row["id"]:
                raise ValidationError("id must be a non-empty string")
            if not isinstance(row["claim_id"], str) or not row["claim_id"]:
                raise ValidationError("claim_id must be a non-empty string")
            if row.get("note") is not None and not isinstance(row["note"], str):
                raise ValidationError("note must be a string or null")
            if row.get("run_id") is not None and not isinstance(row["run_id"], str):
                raise ValidationError("run_id must be a string or null")
            if not isinstance(row["created_at"], str) or not row["created_at"]:
                raise ValidationError("created_at must be a non-empty string")
        except (KeyError, TypeError, ValueError, ValidationError) as exc:
            problems.append(f"feedback row is not a valid verdict: {exc}")
            continue
        if row["id"] in feedback_ids:
            problems.append(f"feedback {row['id']} appears twice")
        feedback_ids.add(row["id"])
        if row["claim_id"] not in seen:
            problems.append(f"feedback {row['id']} cites claim {row['claim_id']} outside the pack")
        valid_feedback.append(row)
    order = [(str(row["created_at"]), str(row["id"])) for row in valid_feedback]
    if order != sorted(order):
        problems.append("feedback.jsonl is not in canonical (created_at, id) order")
    texts = _artifact_texts(members)
    for digest, text in texts.items():
        # Content addressing is over the normalized text: an artifact store
        # keys the same bytes this way, and a raw-CRLF member would otherwise
        # land under a digest the store never answers to.
        if sha256_of(normalize_text(text)) != digest:
            problems.append(f"artifact {digest} does not hash to its name")
    for entity_id, payload in payloads.items():
        declared = payload.get("artifact_sha256")
        if not isinstance(declared, str) or not declared:
            continue
        if declared in texts:
            continue
        if not require_artifacts:
            continue
        if artifact_store is not None and artifact_store.has(declared):
            # A closed text may be absent from the pack and still be verifiable
            # locally; the caller's own store is the only place it can live.
            continue
        problems.append(f"artifact {declared} is declared but not shipped ({entity_id})")
    counted: dict[str, int] = dict(kinds)
    counted["links"] = len(links)
    counted["topics"] = len(topics)
    counted["artifacts"] = len(texts)
    counted["session_facts"] = len(valid_facts)
    if _FEEDBACK in members:
        counted["feedback"] = len(valid_feedback)
    if dict(manifest.counts) != counted:
        problems.append(
            f"manifest counts {dict(manifest.counts)} do not match the archive {counted}"
        )
    if dict(manifest.licenses) != licenses:
        problems.append(
            f"manifest licenses {dict(manifest.licenses)} do not match the archive {licenses}"
        )
    if len(topics) == 1:
        expected_domain = str(topics[0].get("domain") or "biomed")
        if manifest.domain != expected_domain:
            problems.append(
                f"manifest domain {manifest.domain!r} does not match the topic {expected_domain!r}"
            )
    return PackVerification(manifest=manifest, valid=not problems, problems=tuple(problems))


def _artifact_texts(members: Mapping[str, bytes]) -> dict[str, str]:
    """The open-licence texts a pack ships, keyed by their digest, normalized."""
    texts: dict[str, str] = {}
    for name, data in members.items():
        if not name.startswith(_ARTIFACTS) or not name.endswith(".txt"):
            continue
        digest = name[len(_ARTIFACTS) : -len(".txt")]
        texts[digest] = normalize_text(data.decode("utf-8"))
    return texts


def _verify_quotes(
    entities: Sequence[Mapping[str, Any]],
    texts: Mapping[str, str],
    artifact_store: ArtifactStore | None,
    verify_quotes: bool,
) -> int:
    """Check every quoted span against the artifact it claims, or refuse.

    A claim is evidence only if its quote lands on the artifact bytes. The pack
    ships open texts; a closed one must come from the caller's own store, and
    if it is nowhere to be found the import refuses instead of importing an
    unverifiable quote.
    """
    if not verify_quotes:
        # The contract says verify_quotes=False transfers records without
        # checking quotes, even when the pack ships the text.
        return 0
    papers = {str(row["id"]): row["payload"] for row in entities if str(row.get("kind")) == "paper"}
    checked = 0
    for row in entities:
        if str(row.get("kind")) not in ("claim", "context"):
            continue
        entity_id = str(row["id"])
        payload = row["payload"]
        digest = papers.get(str(payload.get("paper_id")), {}).get("artifact_sha256")
        text = texts.get(str(digest)) if digest else None
        if text is None and artifact_store is not None and isinstance(digest, str):
            text = artifact_store.get(digest) if artifact_store.has(digest) else None
        if text is None:
            raise ValidationError(
                f"quote of {entity_id} cannot be verified: artifact {digest} is unavailable"
            )
        text = normalize_text(text)
        if isinstance(digest, str) and sha256_of(text) != digest:
            raise ValidationError(f"artifact {digest} does not hash to its declared digest")
        offsets = payload["quote_offsets"]
        problem = check_quote(text, (int(offsets[0]), int(offsets[1])), str(payload["quote"]))
        if problem is not None:
            raise ValidationError(f"{entity_id}: {problem}")
        checked += 1
    return checked


def _install_artifacts(texts: Mapping[str, str], artifact_store: ArtifactStore | None) -> None:
    """Put shipped texts into the caller's store before any row points at them."""
    if artifact_store is None:
        return
    for text in texts.values():
        artifact_store.put(text)


def import_pack(
    store: LiseStore,
    pack_path: Path,
    *,
    artifact_store: ArtifactStore | None = None,
    verify_quotes: bool = True,
    run_id: str | None = None,
) -> PackImportReport:
    """Import a verified pack in one transaction; a refusal writes nothing.

    Every check runs against the read members before the first INSERT, so a
    tampered quote, a broken merkle root or a conflicting identity leaves the
    database exactly as it was. Re-importing the same pack skips what is
    already there and reports it, so the call is idempotent.
    """
    members = _read_archive(pack_path)
    verification = _inspect(members, artifact_store=artifact_store, require_artifacts=False)
    if not verification.valid:
        raise ValidationError("invalid knowledge pack: " + "; ".join(verification.problems))
    problems: list[str] = []
    entities = _read_rows(members, _ENTITIES, problems)
    links = _read_rows(members, _LINKS, problems)
    topics = _read_rows(members, _TOPICS, problems)
    facts = _read_rows(members, _FACTS, problems)
    feedback = _read_rows(members, _FEEDBACK, problems)
    if problems:
        raise ValidationError("invalid knowledge pack: " + "; ".join(problems))
    texts = _artifact_texts(members)
    checked = _verify_quotes(entities, texts, artifact_store, verify_quotes)
    imported: dict[str, int] = {}
    skipped: dict[str, int] = {}
    inserted_links = 0
    inserted_artifacts = 0
    inserted_facts = 0
    inserted_feedback = 0
    ordered = sorted(
        entities,
        key=lambda row: (_IMPORT_KIND_ORDER.get(str(row.get("kind")), 1), str(row["id"])),
    )
    with store.write_transaction() as conn:
        # Topics first: the claim-index trigger reads the topic's domain while
        # the claim row itself is inserted.
        for row in topics:
            incoming = (
                str(row.get("title") or ""),
                str(row.get("question") or ""),
                str(row.get("created_at") or _now()),
                str(row.get("domain") or "biomed"),
            )
            present = conn.execute(
                "SELECT title, question, created_at, domain FROM corpus_topics WHERE id = ?",
                (str(row.get("id") or ""),),
            ).fetchone()
            if present is not None:
                stored_topic = tuple(str(present[index]) for index in range(4))
                if stored_topic != incoming:
                    raise ValidationError(
                        f"topic {row.get('id')!r} differs from the topic already stored;"
                        " the claim index would read the wrong domain"
                    )
                continue
            conn.execute(
                "INSERT INTO corpus_topics"
                " (id, title, question, created_at, domain) VALUES (?, ?, ?, ?, ?)",
                (str(row.get("id") or ""), *incoming),
            )
        for row in facts:
            session_id = str(row["session_id"])
            kind = str(row["kind"])
            revision = int(row["revision"])
            payload = row["payload"]
            present = conn.execute(
                "SELECT payload FROM session_facts WHERE session_id = ? AND kind = ?"
                " AND revision = ?",
                (session_id, kind, revision),
            ).fetchone()
            if present is not None:
                if json.loads(str(present["payload"])) != payload:
                    raise ValidationError(
                        f"session fact {session_id}/{kind}/{revision} differs from the"
                        " record already stored"
                    )
                continue
            conn.execute(
                "INSERT INTO session_facts (session_id, kind, revision, payload, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    session_id,
                    kind,
                    revision,
                    _canonical_json(payload),
                    str(row.get("created_at") or _now()),
                ),
            )
            inserted_facts += 1
        for digest, text in texts.items():
            cursor = conn.execute(
                "INSERT OR IGNORE INTO corpus_artifacts"
                " (sha256, uri, chars, bytes, created_at) VALUES (?, ?, ?, ?, ?)",
                (digest, f"pack:{digest}", len(text), len(text.encode("utf-8")), _now()),
            )
            inserted_artifacts += cursor.rowcount
        for row in ordered:
            entity_id = str(row["id"])
            kind = str(row["kind"])
            payload = row["payload"]
            found = conn.execute(
                "SELECT payload, topic_id, session_id FROM corpus_entities WHERE id = ?",
                (entity_id,),
            ).fetchone()
            if found is not None:
                same_binding = str(found["topic_id"]) == str(row.get("topic_id")) and str(
                    found["session_id"]
                ) == str(row.get("session_id"))
                if json.loads(str(found["payload"])) != payload or not same_binding:
                    raise ValidationError(
                        f"entity {entity_id} differs from the record already stored;"
                        " one id cannot hold two payloads or two scopes"
                    )
                skipped[kind] = skipped.get(kind, 0) + 1
                continue
            key = identity_key(kind, payload)
            if key is not None:
                rival = conn.execute(
                    "SELECT id FROM corpus_entities WHERE dedupe_key = ?", (key,)
                ).fetchone()
                if rival is not None:
                    raise ValidationError(
                        f"{kind} {entity_id} duplicates the identity of {rival['id']};"
                        " merge the two corpora before importing"
                    )
            conn.execute(
                "INSERT INTO corpus_entities"
                " (id, kind, topic_id, session_id, created_at, payload, dedupe_key, run_id,"
                "  published_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    entity_id,
                    kind,
                    row.get("topic_id"),
                    row.get("session_id"),
                    str(row.get("created_at") or _now()),
                    _canonical_json(payload),
                    key,
                    run_id or row.get("run_id"),
                    published_day(payload),
                ),
            )
            if kind == "paper":
                for scheme, value in canonical_identifiers(payload).items():
                    conn.execute(
                        "INSERT OR IGNORE INTO paper_identifiers"
                        " (scheme, value, paper_id, created_at) VALUES (?, ?, ?, ?)",
                        (scheme, value, entity_id, _now()),
                    )
            elif kind == "entity":
                for name in canonical_entity_names(payload):
                    conn.execute(
                        "INSERT OR IGNORE INTO corpus_entity_names"
                        " (type, name, node_id, created_at) VALUES (?, ?, ?, ?)",
                        (str(payload.get("type") or ""), name, entity_id, _now()),
                    )
            imported[kind] = imported.get(kind, 0) + 1
        for row in links:
            version = int(row.get("version") or 1)
            latest = conn.execute(
                "SELECT version, confidence, reviewer_id, run_id, justification, source,"
                " resolve_method, valid_from, valid_to FROM corpus_links"
                " WHERE src_id = ? AND dst_id = ? AND rel = ? ORDER BY version DESC LIMIT 1",
                (str(row["src_id"]), str(row["dst_id"]), str(row["rel"])),
            ).fetchone()
            if latest is not None:
                stored_version = int(latest["version"])
                if stored_version > version:
                    continue
                if stored_version == version:
                    stored_link = (
                        float(latest["confidence"]),
                        str(latest["reviewer_id"]),
                        latest["run_id"],
                        latest["justification"],
                        latest["source"],
                        latest["resolve_method"],
                        latest["valid_from"],
                        latest["valid_to"],
                    )
                    incoming_link = (
                        float(row.get("confidence") or 1.0),
                        str(row.get("reviewer_id") or "agent"),
                        row.get("run_id"),
                        row.get("justification"),
                        row.get("source"),
                        row.get("resolve_method"),
                        row.get("valid_from"),
                        row.get("valid_to"),
                    )
                    if stored_link != incoming_link:
                        raise ValidationError(
                            f"link {row['src_id']}->{row['dst_id']} ({row['rel']}) v{version}"
                            " differs from the link already stored"
                        )
                    continue
            cursor = conn.execute(
                "INSERT INTO corpus_links"
                " (src_id, dst_id, rel, version, confidence, reviewer_id, run_id, created_at,"
                "  justification, source, resolve_method, valid_from, valid_to)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(row["src_id"]),
                    str(row["dst_id"]),
                    str(row["rel"]),
                    int(row.get("version") or 1),
                    float(row.get("confidence") or 1.0),
                    str(row.get("reviewer_id") or "agent"),
                    row.get("run_id"),
                    str(row.get("created_at") or _now()),
                    row.get("justification"),
                    row.get("source"),
                    row.get("resolve_method"),
                    row.get("valid_from"),
                    row.get("valid_to"),
                ),
            )
            inserted_links += cursor.rowcount
        for row in feedback:
            feedback_id = str(row["id"])
            feedback_row = (
                str(row["claim_id"]),
                str(row["verdict"]),
                row.get("note"),
                row.get("run_id"),
                str(row["created_at"]),
            )
            present = conn.execute(
                "SELECT claim_id, verdict, note, run_id, created_at FROM claim_feedback"
                " WHERE id = ?",
                (feedback_id,),
            ).fetchone()
            if present is not None:
                if tuple(present) != feedback_row:
                    raise ValidationError(
                        f"feedback {feedback_id} differs from the record already stored"
                    )
                continue
            conn.execute(
                "INSERT INTO claim_feedback"
                " (id, claim_id, verdict, note, run_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (feedback_id, *feedback_row),
            )
            inserted_feedback += 1
        if "entity" in imported:
            conn.execute(
                "UPDATE corpus_meta SET value = value + 1 WHERE key = 'entity_names_epoch'"
            )
        # Pack imports write corpus rows directly, so they must invalidate
        # keyset cursors just like the store's add_entity/update_payload paths.
        conn.execute(
            "INSERT INTO corpus_meta (key, value) VALUES ('corpus_write_epoch', 1)"
            " ON CONFLICT(key) DO UPDATE SET value = value + 1"
        )
        store.add_audit(
            "agent",
            "import_pack",
            None,
            f"imported {pack_path.name}: {sum(imported.values())} entities,"
            f" {inserted_links} links, {inserted_facts} facts",
            run_id,
        )
    # Only a committed import may touch the caller's artifact store: a refused
    # one leaves both the database and the store exactly as they were.
    _install_artifacts(texts, artifact_store)
    return PackImportReport(
        imported=imported,
        skipped=skipped,
        links=inserted_links,
        artifacts=inserted_artifacts,
        facts=inserted_facts,
        quotes_checked=checked,
        merkle_sha256=verification.manifest.merkle_sha256,
        feedback=inserted_feedback,
    )
