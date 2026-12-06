"""Query embedding for the dense ranker: one protocol, two local-first tools.

The retriever must not depend on a network to use its dense index, and it must
not require the caller to hand it a vector on every call. A `QueryEmbedder`
turns the query text into that vector; `HashedQueryEmbedder` does it locally and
deterministically, `HttpQueryEmbedder` speaks the OpenAI-compatible
`/v1/embeddings` protocol when a deployment has a model for it.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Protocol

from lise.ingest.errors import TransportError
from lise.models import ValidationError

__all__ = ["HashedQueryEmbedder", "HttpQueryEmbedder", "QueryEmbedder"]

_TOKEN = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)


class QueryEmbedder(Protocol):
    """One text to one vector; `dims` must match the stored index."""

    dims: int

    def embed_query(self, text: str) -> Sequence[float]: ...


class HashedQueryEmbedder:
    """Deterministic signed feature hashing: no network, no model, same vector.

    A token maps to one bucket by a stable digest, with a sign taken from the
    same digest. The vector is L2-normalised, so the binary quantisation the
    lake stores keeps its meaning. This is a retrieval heuristic, not a semantic
    model: it bridges spelling, not meaning.
    """

    def __init__(self, dims: int = 256) -> None:
        if isinstance(dims, bool) or not isinstance(dims, int) or dims <= 0:
            raise ValueError("dims must be a positive integer")
        self.dims = dims

    def embed_query(self, text: str) -> tuple[float, ...]:
        vector = [0.0] * self.dims
        for token in _TOKEN.findall(text.casefold()):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            value = int.from_bytes(digest, "big")
            vector[value % self.dims] += 1.0 if value >> 63 else -1.0
        norm = math.sqrt(sum(value * value for value in vector))
        if not norm:
            return tuple(vector)
        return tuple(value / norm for value in vector)


EmbeddingTransport = Callable[
    [str, Mapping[str, str], bytes, float], tuple[int, Mapping[str, str], bytes]
]


def _urllib_post(
    url: str, headers: Mapping[str, str], body: bytes, timeout: float
) -> tuple[int, Mapping[str, str], bytes]:
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310
            return int(response.status), dict(response.headers.items()), response.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), dict(exc.headers.items()), exc.read()


class HttpQueryEmbedder:
    """Embed a query through an OpenAI-compatible `/v1/embeddings` endpoint."""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        api_key: str = "",
        dims: int = 256,
        transport: EmbeddingTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        if isinstance(dims, bool) or not isinstance(dims, int) or dims <= 0:
            raise ValueError("dims must be a positive integer")
        if not base_url.strip():
            raise ValueError("base_url must be non-empty")
        if not model.strip():
            raise ValueError("model must be non-empty")
        self.dims = dims
        self._url = base_url.rstrip("/") + "/embeddings"
        self._model = model
        self._api_key = api_key
        self._transport = transport if transport is not None else _urllib_post
        self._timeout = timeout

    def embed_query(self, text: str) -> tuple[float, ...]:
        if not text.strip():
            raise ValidationError("an embedding needs a non-empty query")
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = "Bearer " + self._api_key
        body = json.dumps(
            {"model": self._model, "input": text},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        try:
            status, _headers, payload = self._transport(self._url, headers, body, self._timeout)
        except OSError as exc:
            raise TransportError(self._url, attempts=1, reason=f"network failure: {exc}") from exc
        if status != 200:
            raise TransportError(self._url, attempts=1, reason=f"HTTP {status}")
        return self._parse(payload)

    def _parse(self, payload: bytes) -> tuple[float, ...]:
        try:
            data = json.loads(payload)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValidationError(f"embedding response is not JSON: {exc}") from exc
        rows = data.get("data") if isinstance(data, Mapping) else None
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], Mapping):
            raise ValidationError("embedding response has no data[0]")
        raw = rows[0].get("embedding")
        if not isinstance(raw, list) or not raw:
            raise ValidationError("embedding response has no vector")
        if len(raw) != self.dims:
            raise ValidationError(
                f"embedding has {len(raw)} dimensions; the index expects {self.dims}"
            )
        vector: list[float] = []
        for value in raw:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValidationError("embedding values must be numbers")
            number = float(value)
            if not math.isfinite(number):
                raise ValidationError("embedding values must be finite")
            vector.append(number)
        return tuple(vector)
