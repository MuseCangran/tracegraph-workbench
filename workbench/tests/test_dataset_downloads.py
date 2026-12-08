"""Offline transfer contract tests; all HTTP bodies are synthetic."""

import hashlib
import json

import httpx
import pytest

from workbench.evaluation.downloads import (
    download,
    inspect_file,
    partial_info,
    save,
    spec_id,
)


def spec(body=b"synthetic content", **extra):
    return {
        "name": "data.json",
        "url": "https://fixture.invalid/fixed/data.json",
        "bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
        **extra,
    }


def test_download_then_skip_without_network(tmp_path):
    body = b"synthetic content"
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            200, stream=httpx.ByteStream(body), headers={"etag": '"v1"'}
        )

    budget = {"remaining": 100}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        download(client, tmp_path, spec(), budget)
        assert download(client, tmp_path, spec(), budget)["action"] == "skip_verified"
    assert len(calls) == 1 and budget["remaining"] == 100 - len(body)
    assert (tmp_path / "data.json").stat().st_mode & 0o777 == 0o600


def test_existing_multihop_style_copy_needs_no_http(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "data.json").write_bytes(b"synthetic content")

    def no_http(request):
        raise AssertionError("cache hit must not make any request")

    budget = {"remaining": 1}
    with httpx.Client(transport=httpx.MockTransport(no_http)) as client:
        download(client, tmp_path / "out", spec(), budget, cache)
    assert budget["remaining"] == 1
    assert (cache / "data.json").read_bytes() == (
        tmp_path / "out/data.json"
    ).read_bytes()


def test_resume_only_missing_bytes(tmp_path):
    body = b"synthetic content"
    item = spec()
    (tmp_path / "data.json.part").write_bytes(body[:5])
    save(
        tmp_path / "data.json.part.json",
        {"spec_id": spec_id(item), "etag": '"v1"', "complete": False},
    )

    def handler(request):
        assert request.headers["range"] == "bytes=5-"
        assert request.headers["if-range"] == '"v1"'
        return httpx.Response(
            206,
            stream=httpx.ByteStream(body[5:]),
            headers={
                "etag": '"v1"',
                "content-range": f"bytes 5-{len(body) - 1}/{len(body)}",
            },
        )

    budget = {"remaining": len(body) - 5}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        download(client, tmp_path, item, budget)
    assert budget["remaining"] == 0
    assert (tmp_path / "data.json").read_bytes() == body


@pytest.mark.parametrize(
    "status,headers", [(200, {}), (206, {"content-range": "bytes 0-16/17"})]
)
def test_range_ignored_or_invalid_stops_without_overwrite(tmp_path, status, headers):
    item = spec()
    (tmp_path / "data.json.part").write_bytes(b"synth")
    save(tmp_path / "data.json.part.json", {"spec_id": spec_id(item)})
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(
                status, content=b"synthetic content", headers=headers
            )
        )
    ) as client:
        with pytest.raises(ValueError):
            download(client, tmp_path, item, {"remaining": 100})
    assert (tmp_path / "data.json.part").read_bytes() == b"synth"
    assert not (tmp_path / "data.json").exists()


def test_budget_and_corrupt_existing_fail_before_network(tmp_path):
    def forbidden(request):
        raise AssertionError("must not make requests")

    with httpx.Client(transport=httpx.MockTransport(forbidden)) as client:
        with pytest.raises(ValueError, match="budget"):
            download(client, tmp_path, spec(), {"remaining": 1})
        (tmp_path / "data.json").write_bytes(b"wrong")
        with pytest.raises(ValueError, match="size"):
            download(client, tmp_path, spec(), {"remaining": 100})
    assert (tmp_path / "data.json").read_bytes() == b"wrong"


def test_stream_interruption_preserves_verified_prefix_for_resume(tmp_path):
    body = b"x" * 65536 + b"end"
    item = spec(body)

    class Broken(httpx.SyncByteStream):
        def __iter__(self):
            yield body[:65536]
            raise httpx.ReadError("synthetic interruption")

    with httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(
                200,
                stream=Broken(),
                headers={"content-length": str(len(body)), "etag": '"v1"'},
            )
        )
    ) as client:
        with pytest.raises(httpx.ReadError):
            download(client, tmp_path, item, {"remaining": 100000})
    assert partial_info(tmp_path / "data.json.part", item)[0] == 65536
    assert inspect_file(tmp_path, item)["remaining_bytes"] == 3


def test_git_blob_checksum_and_pinned_etag_receipt(tmp_path):
    body = b"synthetic content"
    item = spec()
    del item["sha256"]
    item["git_blob_sha1"] = hashlib.sha1(
        f"blob {len(body)}\0".encode() + body
    ).hexdigest()
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, stream=httpx.ByteStream(body))
        )
    ) as client:
        download(client, tmp_path / "git", item, {"remaining": 100})
    del item["git_blob_sha1"]
    item["etag"] = '"pinned"'
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(
                200, stream=httpx.ByteStream(body), headers={"etag": '"pinned"'}
            )
        )
    ) as client:
        download(client, tmp_path / "etag", item, {"remaining": 100})
    assert inspect_file(tmp_path / "etag", item)["action"] == "skip_verified"
    receipt = json.loads((tmp_path / "etag/data.json.download.json").read_text())
    assert receipt["upstream_digest"] is None
    assert receipt["verification"] == "pinned_commit_etag_size_and_local_sha256"


def test_zero_byte_interrupted_file_can_restart(tmp_path):
    item = spec()
    (tmp_path / "data.json.part").touch()
    save(
        tmp_path / "data.json.part.json", {"spec_id": spec_id(item), "complete": False}
    )
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, stream=httpx.ByteStream(b"synthetic content"))
        )
    ) as client:
        download(client, tmp_path, item, {"remaining": 100})
    assert (tmp_path / "data.json").read_bytes() == b"synthetic content"
