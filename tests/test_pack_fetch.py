"""pack fetch: verified, atomic downloads of release assets."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from lise.cli import main
from lise.models import ValidationError
from lise.packbuild import fetch_pack

PAYLOAD = b"a deterministic pack body\n"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _host(tmp_path: Path, *, name: str = "alpha", payload: bytes = PAYLOAD) -> Path:
    host = tmp_path / "host"
    host.mkdir(exist_ok=True)
    (host / f"{name}.pack").write_bytes(payload)
    return host


def _sums(host: Path, name: str, digest: str) -> None:
    (host / "SHA256SUMS").write_text(f"{digest}  {name}.pack\n", encoding="utf-8")


def test_fetch_writes_a_verified_pack_atomically(tmp_path: Path) -> None:
    host = _host(tmp_path)
    digest = _digest(PAYLOAD)
    _sums(host, "alpha", digest)
    out = tmp_path / "downloads"

    report = fetch_pack("alpha", out_dir=out, base_url=host.resolve().as_uri())

    assert report.name == "alpha"
    assert report.path == out / "alpha.pack"
    assert report.sha256 == digest
    assert report.bytes == len(PAYLOAD)
    assert (out / "alpha.pack").read_bytes() == PAYLOAD
    assert list(out.glob("*.partial")) == []


def test_fetch_accepts_an_explicit_sha256_without_a_checksums_file(tmp_path: Path) -> None:
    host = _host(tmp_path)
    out = tmp_path / "downloads"

    report = fetch_pack(
        "alpha",
        out_dir=out,
        base_url=host.resolve().as_uri(),
        sha256=_digest(PAYLOAD),
    )

    assert report.sha256 == _digest(PAYLOAD)
    assert (out / "alpha.pack").read_bytes() == PAYLOAD


def test_fetch_refuses_a_checksum_mismatch(tmp_path: Path) -> None:
    host = _host(tmp_path)
    _sums(host, "alpha", "0" * 64)
    out = tmp_path / "downloads"

    with pytest.raises(ValidationError, match="sha256"):
        fetch_pack("alpha", out_dir=out, base_url=host.resolve().as_uri())
    assert not (out / "alpha.pack").exists()
    assert list(out.glob("*.partial")) == []


def test_fetch_refuses_an_explicit_sha256_mismatch(tmp_path: Path) -> None:
    host = _host(tmp_path)
    out = tmp_path / "downloads"

    with pytest.raises(ValidationError, match="sha256"):
        fetch_pack("alpha", out_dir=out, base_url=host.resolve().as_uri(), sha256="1" * 64)
    assert not (out / "alpha.pack").exists()


def test_fetch_refuses_a_missing_checksum_entry(tmp_path: Path) -> None:
    host = _host(tmp_path)
    (host / "SHA256SUMS").write_text(f"{_digest(PAYLOAD)}  other.pack\n", encoding="utf-8")

    with pytest.raises(ValidationError, match="checksums"):
        fetch_pack("alpha", out_dir=tmp_path / "downloads", base_url=host.resolve().as_uri())


def test_fetch_refuses_a_missing_asset(tmp_path: Path) -> None:
    host = tmp_path / "host"
    host.mkdir()

    with pytest.raises(ValidationError, match="download"):
        fetch_pack(
            "alpha",
            out_dir=tmp_path / "downloads",
            base_url=host.resolve().as_uri(),
            sha256=_digest(PAYLOAD),
        )


@pytest.mark.parametrize("name", ["../evil", "a/b", "/abs", "", "..", "x" * 65, "a b"])
def test_fetch_refuses_an_unsafe_name(tmp_path: Path, name: str) -> None:
    host = _host(tmp_path)
    with pytest.raises(ValidationError, match="name"):
        fetch_pack(
            name,
            out_dir=tmp_path / "downloads",
            base_url=host.resolve().as_uri(),
            sha256=_digest(PAYLOAD),
        )


def test_fetch_cli_prints_the_result(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    host = _host(tmp_path)
    digest = _digest(PAYLOAD)
    out = tmp_path / "downloads"

    code = main(
        [
            "pack",
            "fetch",
            "alpha",
            "--out",
            str(out),
            "--base-url",
            host.resolve().as_uri(),
            "--sha256",
            digest,
        ]
    )

    assert code == 0
    printed = capsys.readouterr().out
    assert "alpha.pack" in printed
    assert (out / "alpha.pack").read_bytes() == PAYLOAD


def test_fetch_report_as_dict(tmp_path: Path) -> None:
    host = _host(tmp_path)
    report = fetch_pack(
        "alpha",
        out_dir=tmp_path / "downloads",
        base_url=host.resolve().as_uri(),
        sha256=_digest(PAYLOAD),
    )
    assert report.as_dict() == {
        "name": "alpha",
        "path": str(tmp_path / "downloads" / "alpha.pack"),
        "sha256": _digest(PAYLOAD),
        "bytes": len(PAYLOAD),
    }


@pytest.mark.parametrize("digest", ["abc", "z" * 64])
def test_fetch_rejects_a_bad_explicit_digest(tmp_path: Path, digest: str) -> None:
    host = _host(tmp_path)
    with pytest.raises(ValidationError, match="--sha256"):
        fetch_pack(
            "alpha",
            out_dir=tmp_path / "downloads",
            base_url=host.resolve().as_uri(),
            sha256=digest,
        )


def test_fetch_rejects_a_malformed_checksum_entry(tmp_path: Path) -> None:
    host = _host(tmp_path)
    (host / "SHA256SUMS").write_text("not-a-digest  alpha.pack\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="not a sha256"):
        fetch_pack("alpha", out_dir=tmp_path / "downloads", base_url=host.resolve().as_uri())


def test_fetch_ignores_blank_checksum_lines_and_honours_a_starred_name(tmp_path: Path) -> None:
    host = _host(tmp_path)
    (host / "SHA256SUMS").write_text("\n" + _digest(PAYLOAD) + " *alpha.pack\n", encoding="utf-8")
    report = fetch_pack("alpha", out_dir=tmp_path / "downloads", base_url=host.resolve().as_uri())
    assert report.sha256 == _digest(PAYLOAD)


def test_fetch_accepts_a_separate_checksums_url(tmp_path: Path) -> None:
    host = _host(tmp_path)
    other = tmp_path / "checksums"
    other.mkdir()
    _sums(other, "alpha", _digest(PAYLOAD))
    report = fetch_pack(
        "alpha",
        out_dir=tmp_path / "downloads",
        base_url=host.resolve().as_uri(),
        checksums_url=(other / "SHA256SUMS").resolve().as_uri(),
    )
    assert report.sha256 == _digest(PAYLOAD)


def test_installed_bytes_equal_the_verified_digest(tmp_path: Path) -> None:
    host = _host(tmp_path)
    digest = _digest(PAYLOAD)
    out = tmp_path / "downloads"

    report = fetch_pack("alpha", out_dir=out, base_url=host.resolve().as_uri(), sha256=digest)

    assert hashlib.sha256(report.path.read_bytes()).hexdigest() == report.sha256 == digest


def test_a_preplanted_partial_symlink_is_not_used(tmp_path: Path) -> None:
    host = _host(tmp_path)
    out = tmp_path / "downloads"
    out.mkdir()
    victim = out / "victim.txt"
    victim.write_bytes(b"untouched")
    (out / "alpha.pack.partial").symlink_to(victim)

    report = fetch_pack(
        "alpha", out_dir=out, base_url=host.resolve().as_uri(), sha256=_digest(PAYLOAD)
    )

    assert victim.read_bytes() == b"untouched"
    assert report.path.read_bytes() == PAYLOAD
    assert (out / "alpha.pack.partial").is_symlink()


def test_checksums_with_a_duplicate_name_is_refused(tmp_path: Path) -> None:
    host = _host(tmp_path)
    digest = _digest(PAYLOAD)
    (host / "SHA256SUMS").write_text(
        f"{digest}  alpha.pack\n{digest}  alpha.pack\n", encoding="utf-8"
    )
    with pytest.raises(ValidationError, match="more than once"):
        fetch_pack("alpha", out_dir=tmp_path / "downloads", base_url=host.resolve().as_uri())


def test_checksums_with_extra_fields_is_refused(tmp_path: Path) -> None:
    host = _host(tmp_path)
    digest = _digest(PAYLOAD)
    (host / "SHA256SUMS").write_text(f"{digest} evil.pack alpha.pack\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="exactly two fields"):
        fetch_pack("alpha", out_dir=tmp_path / "downloads", base_url=host.resolve().as_uri())


def test_checksums_with_a_traversal_name_is_refused(tmp_path: Path) -> None:
    host = _host(tmp_path)
    digest = _digest(PAYLOAD)
    (host / "SHA256SUMS").write_text(f"{digest}  ../alpha.pack\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="unsafe filename"):
        fetch_pack("alpha", out_dir=tmp_path / "downloads", base_url=host.resolve().as_uri())


def test_checksums_file_has_a_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import lise.packbuild as module

    host = _host(tmp_path)
    _sums(host, "alpha", _digest(PAYLOAD))
    monkeypatch.setattr(module, "_MAX_SUMS_BYTES", 4)
    with pytest.raises(ValidationError, match="exceeds 4 bytes"):
        fetch_pack("alpha", out_dir=tmp_path / "downloads", base_url=host.resolve().as_uri())


def test_fetch_refuses_an_unsupported_scheme(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="scheme"):
        fetch_pack(
            "alpha",
            out_dir=tmp_path / "downloads",
            base_url="ftp://example.invalid/",
            sha256=_digest(PAYLOAD),
        )


def test_fetch_reports_a_symlinked_destination_separately(tmp_path: Path) -> None:
    host = _host(tmp_path)
    out = tmp_path / "downloads"
    out.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"untouched")
    (out / "alpha.pack").symlink_to(outside)

    with pytest.raises(ValidationError, match="unsafe pack destination"):
        fetch_pack("alpha", out_dir=out, base_url=host.resolve().as_uri(), sha256=_digest(PAYLOAD))
    assert outside.read_bytes() == b"untouched"
