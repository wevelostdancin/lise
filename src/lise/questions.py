"""Research questions: stable identity, append-only answers, honest diff.

A question is an entity of its own, not a label on a run. The key is derived
from the normalised text, domain and topic, so a repeated ask is idempotent
and a rephrasing is a different question rather than a silent new version of
the old one. Every answer version records the corpus and configuration state
that produced it: a diff must say *which* reason changed, never collapse
several causes into one flag.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from lise.kernel import LiseStore
from lise.models import ALLOWED_USE, MAX_PAYLOAD_BYTES, ValidationError

__all__ = [
    "CONFIG_KEYS",
    "QUESTION_DIFF_KEYS",
    "append_answer",
    "create_question",
    "get_question",
    "latest_version",
    "list_questions",
    "list_versions",
    "question_diff",
    "question_key_for",
]

#: The configuration that can explain a changed answer.
CONFIG_KEYS = ("model", "prompt_version", "seed", "temperature")

#: The independent reasons a diff can report.
QUESTION_DIFF_KEYS = (
    "new_papers",
    "removed_papers",
    "corpus_changes",
    "config_changes",
    "added_tokens",
    "removed_tokens",
    "answer_changed",
)

_Q_COLUMNS = "id, question_key, text, domain, topic_id, created_at, created_by"
_V_COLUMNS = (
    "id, question_id, version, run_id, answer_sha256, answer_chars, answer, cited_tokens,"
    " corpus_state, config_state, note, created_at"
)


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _normalized_parts(text: str, domain: str, topic_id: str) -> tuple[str, str, str]:
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("a question needs non-empty text")
    if not isinstance(domain, str) or not domain.strip():
        raise ValidationError("domain must be a non-empty string")
    if not isinstance(topic_id, str):
        raise ValidationError("topic_id must be a string")
    normalized = " ".join(unicodedata.normalize("NFC", text).casefold().split())
    return normalized, domain.strip().casefold(), topic_id.strip().casefold()


def question_key_for(text: str, *, domain: str = "biomed", topic_id: str = "") -> str:
    """A collision-free identity: canonical JSON, not a hand-rolled delimiter."""
    parts = _normalized_parts(text, domain, topic_id)
    material = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return "q-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


def _id_for(key: str) -> str:
    return "q" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def create_question(
    store: LiseStore,
    text: str,
    *,
    domain: str = "biomed",
    topic_id: str = "",
    created_by: str = "agent",
) -> str:
    """Create a question once; a repeat of the same key returns the same id."""
    _text, domain, topic_id = _normalized_parts(text, domain, topic_id)
    key = question_key_for(_text, domain=domain, topic_id=topic_id)
    if not isinstance(created_by, str) or not created_by.strip():
        raise ValidationError("created_by must be a non-empty string")
    question_id = _id_for(key)
    with store.write_transaction() as conn:
        existing = conn.execute(
            "SELECT id FROM research_questions WHERE question_key = ?", (key,)
        ).fetchone()
        if existing is not None:
            return str(existing["id"])
        conn.execute(
            "INSERT INTO research_questions"
            " (id, question_key, text, domain, topic_id, created_at, created_by)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (question_id, key, text.strip(), domain, topic_id, _now(), created_by.strip()),
        )
        store.add_audit("agent", "create_question", None, f"question {question_id}")
    return question_id


def _citation_exists(store: LiseStore, token: str) -> bool:
    with store.locked() as conn:
        row = conn.execute(
            "SELECT 1 FROM corpus_entities"
            " WHERE id = ? OR json_extract(payload, '$.citation_token') = ? LIMIT 1",
            (token, token),
        ).fetchone()
    return row is not None


def _answer_text(answer: Mapping[str, Any]) -> str:
    if not isinstance(answer, Mapping):
        raise ValidationError("answer must be a mapping")
    try:
        body = json.loads(
            json.dumps(answer, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"answer is not JSON-serializable: {exc}") from exc
    text = _canonical(body)
    size = len(text.encode("utf-8"))
    if size > MAX_PAYLOAD_BYTES:
        raise ValidationError(f"answer is {size} bytes; the limit is {MAX_PAYLOAD_BYTES}")
    return text


def _corpus_state(state: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(state, (list, tuple)):
        raise ValidationError("corpus_state must be a list")
    rows: list[dict[str, Any]] = []
    for item in state:
        if not isinstance(item, Mapping):
            raise ValidationError("corpus_state entries must be objects")
        paper_id = item.get("paper_id")
        retracted = item.get("retracted")
        allowed = item.get("allowed_use")
        if not isinstance(paper_id, str) or not paper_id:
            raise ValidationError("corpus_state paper_id must be a non-empty string")
        if not isinstance(retracted, bool):
            raise ValidationError("corpus_state retracted must be a boolean")
        if allowed not in ALLOWED_USE:
            raise ValidationError(f"unknown allowed_use {allowed!r}")
        rows.append({"paper_id": paper_id, "retracted": retracted, "allowed_use": allowed})
    return sorted(rows, key=lambda row: row["paper_id"])


def _config_state(config: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(config, Mapping) or set(config) != set(CONFIG_KEYS):
        raise ValidationError(f"config_state needs exactly {list(CONFIG_KEYS)}")
    for key in ("model", "prompt_version", "seed"):
        if not isinstance(config[key], str):
            raise ValidationError(f"config_state {key} must be a string")
    temperature = config["temperature"]
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)):
        raise ValidationError("config_state temperature must be a number")
    return {key: config[key] for key in CONFIG_KEYS}


def append_answer(
    store: LiseStore,
    question_id: str,
    *,
    answer: Mapping[str, Any],
    run_id: str | None = None,
    cited_tokens: Iterable[str] = (),
    corpus_state: list[dict[str, Any]],
    config_state: Mapping[str, Any],
    note: str = "",
) -> int:
    """Append one answer version and return its monotonic version number."""
    body = _answer_text(answer)
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if isinstance(cited_tokens, (str, bytes)):
        raise ValidationError("cited_tokens must be an iterable of tokens")
    tokens = sorted(set(cited_tokens))
    for token in tokens:
        if not isinstance(token, str) or not token:
            raise ValidationError("a cited token must be a non-empty string")
        if not _citation_exists(store, token):
            raise ValidationError(f"citation token {token!r} is not in the corpus")
    state = _corpus_state(corpus_state)
    config = _config_state(config_state)
    if not isinstance(note, str):
        raise ValidationError("note must be a string")
    if run_id is not None and not isinstance(run_id, str):
        raise ValidationError("run_id must be a string or None")

    with store.write_transaction() as conn:
        for item in state:
            paper_id = item["paper_id"]
            row = conn.execute(
                "SELECT kind, payload FROM corpus_entities WHERE id = ?", (paper_id,)
            ).fetchone()
            if row is None or row["kind"] != "paper":
                raise ValidationError(f"corpus_state cites unknown paper {paper_id!r}")
            payload = json.loads(row["payload"])
            expected_retracted = bool(payload.get("is_retracted", False))
            expected_allowed = payload.get("allowed_use") or "unknown"
            if item["retracted"] != expected_retracted:
                raise ValidationError(
                    f"corpus_state retracted for paper {paper_id} does not match the corpus"
                )
            if item["allowed_use"] != expected_allowed:
                raise ValidationError(
                    f"corpus_state allowed_use for paper {paper_id} does not match the corpus"
                )
        if (
            conn.execute("SELECT 1 FROM research_questions WHERE id = ?", (question_id,)).fetchone()
            is None
        ):
            raise ValidationError(f"unknown question {question_id!r}")
        if (
            run_id is not None
            and conn.execute("SELECT 1 FROM corpus_runs WHERE id = ?", (run_id,)).fetchone() is None
        ):
            raise ValidationError(f"unknown run {run_id!r}")
        version = int(
            conn.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM question_versions WHERE question_id = ?",
                (question_id,),
            ).fetchone()[0]
        )
        version_id = hashlib.sha256(f"{question_id}|{version}|{digest}".encode()).hexdigest()[:16]
        conn.execute(
            "INSERT INTO question_versions"
            " (id, question_id, version, run_id, answer_sha256, answer_chars, answer,"
            "  cited_tokens, corpus_state, config_state, note, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                version_id,
                question_id,
                version,
                run_id,
                digest,
                len(body.encode("utf-8")),
                body,
                _canonical(tokens),
                _canonical(state),
                _canonical(config),
                note,
                _now(),
            ),
        )
        store.add_audit(
            "agent", "append_answer", None, f"question {question_id} v{version}", run_id
        )
    return version


def _question(row: Any) -> dict[str, Any]:
    return dict(row)


def get_question(store: LiseStore, question_id: str) -> dict[str, Any]:
    with store.locked() as conn:
        row = conn.execute(
            f"SELECT {_Q_COLUMNS} FROM research_questions WHERE id = ?", (question_id,)
        ).fetchone()
    if row is None:
        raise ValidationError(f"unknown question {question_id!r}")
    return _question(row)


def list_questions(store: LiseStore, *, limit: int = 50) -> list[dict[str, Any]]:
    with store.locked() as conn:
        rows = conn.execute(
            f"SELECT {_Q_COLUMNS} FROM research_questions ORDER BY created_at, id LIMIT ?",
            (max(0, int(limit)),),
        ).fetchall()
    return [_question(row) for row in rows]


def _version(row: Any) -> dict[str, Any]:
    body = dict(row)
    for field in ("answer", "cited_tokens", "corpus_state", "config_state"):
        body[field] = json.loads(body[field])
    return body


def _version_row(conn: Any, question_id: str, version: int) -> Any:
    return conn.execute(
        f"SELECT {_V_COLUMNS} FROM question_versions WHERE question_id = ? AND version = ?",
        (question_id, version),
    ).fetchone()


def list_versions(store: LiseStore, question_id: str) -> list[dict[str, Any]]:
    with store.locked() as conn:
        if (
            conn.execute("SELECT 1 FROM research_questions WHERE id = ?", (question_id,)).fetchone()
            is None
        ):
            raise ValidationError(f"unknown question {question_id!r}")
        rows = conn.execute(
            f"SELECT {_V_COLUMNS} FROM question_versions WHERE question_id = ? ORDER BY version",
            (question_id,),
        ).fetchall()
    return [_version(row) for row in rows]


def latest_version(store: LiseStore, question_id: str) -> int:
    with store.locked() as conn:
        if (
            conn.execute("SELECT 1 FROM research_questions WHERE id = ?", (question_id,)).fetchone()
            is None
        ):
            raise ValidationError(f"unknown question {question_id!r}")
        row = conn.execute(
            "SELECT MAX(version) FROM question_versions WHERE question_id = ?", (question_id,)
        ).fetchone()
    return int(row[0]) if row[0] is not None else 0


def question_diff(
    store: LiseStore, question_id: str, from_version: int, to_version: int
) -> dict[str, Any]:
    """Explain a change by cause; never merge unrelated causes into one flag."""
    if from_version < 1 or to_version < from_version:
        raise ValidationError("diff versions must satisfy 1 <= from <= to")
    with store.locked() as conn:
        old = _version_row(conn, question_id, from_version)
        new = _version_row(conn, question_id, to_version)
    if old is None or new is None:
        raise ValidationError(f"unknown version of question {question_id!r}")
    before, after = _version(old), _version(new)

    old_papers = {row["paper_id"]: row for row in before["corpus_state"]}
    new_papers = {row["paper_id"]: row for row in after["corpus_state"]}
    corpus_changes = [
        {
            "paper_id": paper_id,
            "field": field,
            "from": old_papers[paper_id][field],
            "to": new_papers[paper_id][field],
        }
        for paper_id in sorted(old_papers.keys() & new_papers.keys())
        for field in ("retracted", "allowed_use")
        if old_papers[paper_id][field] != new_papers[paper_id][field]
    ]
    config_changes = {
        key: {"from": before["config_state"][key], "to": after["config_state"][key]}
        for key in sorted(set(before["config_state"]) | set(after["config_state"]))
        if before["config_state"].get(key) != after["config_state"].get(key)
    }
    old_tokens, new_tokens = set(before["cited_tokens"]), set(after["cited_tokens"])
    return {
        "new_papers": sorted(new_papers.keys() - old_papers.keys()),
        "removed_papers": sorted(old_papers.keys() - new_papers.keys()),
        "corpus_changes": corpus_changes,
        "config_changes": config_changes,
        "added_tokens": sorted(new_tokens - old_tokens),
        "removed_tokens": sorted(old_tokens - new_tokens),
        "answer_changed": before["answer_sha256"] != after["answer_sha256"],
    }
