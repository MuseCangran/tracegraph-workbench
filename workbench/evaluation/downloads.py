"""Small pinned dataset downloads; offline plan by default, proxy-aware HTTP resume."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "examples/rag-evaluation/download-sources.json"


def digest(path, git=False):
    h = hashlib.sha1() if git else hashlib.sha256()
    if git:
        h.update(f"blob {path.stat().st_size}\0".encode())
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def save(path, data):
    """Atomic replacement of script-owned checkpoint metadata only."""
    temp = path.with_name(path.name + ".tmp")
    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def spec_id(spec):
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def verify(path, spec, receipt=None, *, freshly_transferred=False):
    if path.is_symlink() or path.stat().st_size != spec["bytes"]:
        raise ValueError("file_size_or_symlink_mismatch:" + spec["name"])
    sha = digest(path)
    if "sha256" in spec:
        valid = sha == spec["sha256"]
    elif "git_blob_sha1" in spec:
        valid = digest(path, git=True) == spec["git_blob_sha1"]
    elif receipt:
        valid = receipt.get("spec_id") == spec_id(spec) and receipt.get("sha256") == sha
    else:
        # Only the completed pinned HTTP transfer may establish the first local hash.
        valid = freshly_transferred
    if not valid:
        raise ValueError("checksum_or_receipt_mismatch:" + spec["name"])
    return sha


def paths(directory, spec):
    target = directory / spec["name"]
    return (
        target,
        target.with_name(target.name + ".part"),
        target.with_name(target.name + ".download.json"),
    )


def partial_info(part, spec):
    meta = part.with_name(part.name + ".json")
    if not part.exists():
        return 0, None
    if part.is_symlink() or not meta.is_file():
        raise ValueError("partial_missing_metadata:" + spec["name"])
    data = json.loads(meta.read_text())
    if data.get("spec_id") != spec_id(spec) or part.stat().st_size > spec["bytes"]:
        raise ValueError("partial_source_changed:" + spec["name"])
    return part.stat().st_size, data


def inspect_file(directory, spec, reuse=None):
    target, part, receipt = paths(directory, spec)
    if target.exists() or target.is_symlink():
        verify(
            target, spec, json.loads(receipt.read_text()) if receipt.exists() else None
        )
        return {"action": "skip_verified", "remaining_bytes": 0}
    if reuse and (reuse / spec["name"]).is_file():
        verify(reuse / spec["name"], spec)
        return {"action": "copy_verified_local", "remaining_bytes": 0}
    offset, _ = partial_info(part, spec)
    return {
        "action": "resume" if offset else "download",
        "remaining_bytes": spec["bytes"] - offset,
    }


def download(client, directory, spec, budget, reuse=None):
    target, part, receipt = paths(directory, spec)
    status = inspect_file(directory, spec, reuse)
    if status["action"] == "skip_verified":
        return status
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if status["action"] == "copy_verified_local":
        # Exclusive destination, no hard link to the original data.
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as out, (reuse / spec["name"]).open("rb") as source:
            shutil.copyfileobj(source, out)
        sha = verify(target, spec)
        save(
            receipt,
            {
                "spec_id": spec_id(spec),
                "url": spec["url"],
                "sha256": sha,
                "bytes": spec["bytes"],
                "source": "verified_local_copy",
            },
        )
        return status
    offset, meta = partial_info(part, spec)
    if spec["bytes"] - offset > budget["remaining"]:
        raise ValueError("download_budget_exceeded_before_request")
    headers = {"Accept-Encoding": "identity"}
    if offset and offset < spec["bytes"]:
        headers["Range"] = f"bytes={offset}-"
        validator = (meta or {}).get("etag")
        if validator and not validator.startswith("W/"):
            headers["If-Range"] = validator
    meta_path = part.with_name(part.name + ".json")
    if offset < spec["bytes"]:
        with client.stream("GET", spec["url"], headers=headers) as response:
            response.raise_for_status()
            if offset and response.status_code != 206:
                raise ValueError("server_ignored_range_no_automatic_redownload")
            if not offset and response.status_code != 200:
                raise ValueError("unexpected_initial_http_status")
            if response.headers.get("content-encoding", "identity") != "identity":
                raise ValueError("encoded_response_not_safe_for_byte_resume")
            if offset:
                expected = f"bytes {offset}-{spec['bytes'] - 1}/{spec['bytes']}"
                if response.headers.get("content-range") != expected:
                    raise ValueError("content_range_mismatch")
            length = response.headers.get("content-length")
            if length is not None and int(length) != spec["bytes"] - offset:
                raise ValueError("response_size_mismatch")
            etag = response.headers.get("etag")
            if spec.get("etag") and etag != spec["etag"]:
                raise ValueError("pinned_source_etag_changed")
            if offset and meta.get("etag") and etag != meta["etag"]:
                raise ValueError("partial_etag_changed")
            save(meta_path, {"spec_id": spec_id(spec), "etag": etag, "complete": False})
            fd = os.open(
                part,
                os.O_WRONLY
                | (os.O_APPEND if part.exists() else os.O_CREAT | os.O_EXCL),
                0o600,
            )
            with os.fdopen(fd, "ab") as stream:
                for block in response.iter_raw(chunk_size=64 * 1024):
                    budget["remaining"] -= len(block)
                    if (
                        budget["remaining"] < 0
                        or stream.tell() + len(block) > spec["bytes"]
                    ):
                        raise ValueError("response_exceeds_declared_size_or_budget")
                    stream.write(block)
                stream.flush()
                os.fsync(stream.fileno())
            save(meta_path, {"spec_id": spec_id(spec), "etag": etag, "complete": True})
    # A full-size interrupted .part without a trusted checksum needs a completed transfer marker.
    meta = json.loads(meta_path.read_text())
    sha = verify(part, spec, freshly_transferred=meta.get("complete") is True)
    if target.exists():
        raise ValueError("destination_appeared_no_overwrite")
    # Write receipt before rename: recovery can always verify the resulting final file.
    save(
        receipt,
        {
            "spec_id": spec_id(spec),
            "url": spec["url"],
            "sha256": sha,
            "bytes": spec["bytes"],
            "etag": meta.get("etag"),
            "source": "http",
            "upstream_digest": spec.get("sha256") or spec.get("git_blob_sha1"),
            "verification": "upstream_digest"
            if spec.get("sha256") or spec.get("git_blob_sha1")
            else "pinned_commit_etag_size_and_local_sha256",
        },
    )
    os.rename(part, target)
    meta_path.unlink()
    return {**status, "action": "downloaded_verified"}


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples (from repository root):
  python -m scripts.download_rag_datasets
  python -m scripts.download_rag_datasets --dataset multihop --execute
  python -m scripts.download_rag_datasets --dataset telequad techqa --execute

Default: all three SMALL datasets, offline plan only, 100 decimal MB limit.
Repeat the same --execute command after interruption to resume .part files.
Existing verified files and this project's previous MultiHop copy use zero network.
Uses HTTP(S)_PROXY/ALL_PROXY/NO_PROXY by default; --direct ignores proxy environment.
No retries, git clone, model calls, ZIP extraction, or large standards repositories.
TechQA corpus.zip is included; current prepare_rag_dataset techqa consumes train.json
contexts only, so full ZIP corpus integration is a separate step, not yet implemented.
TeleQuAD is provided context paragraphs, not complete original standard documents.
Sampling 200-300 QUESTIONS happens after download; keep shared corpus for retrieval.
        """,
    )
    parser.add_argument(
        "--dataset",
        nargs="+",
        choices=["multihop", "telequad", "techqa"],
        default=["multihop", "telequad", "techqa"],
    )
    parser.add_argument("--output", type=Path, default=ROOT / ".local-tmp/datasets")
    parser.add_argument(
        "--max-mb",
        type=float,
        default=100,
        help="Maximum remaining file-body bytes in decimal MB; excludes HTTP headers",
    )
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument(
        "--direct", action="store_true", help="Explicitly bypass environment proxies"
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually copy/download files; otherwise offline plan only",
    )
    args = parser.parse_args()
    if not 0 < args.max_mb <= 100 or not 0 < args.timeout <= 300:
        parser.error("max-mb must be in (0,100]; timeout in (0,300]")
    catalog = json.loads(CATALOG.read_text())["datasets"]
    plan, tasks = [], []
    for name in dict.fromkeys(args.dataset):
        dataset = catalog[name]
        reuse = (
            ROOT / dataset["reuse_directory"]
            if dataset.get("reuse_directory")
            else None
        )
        for spec in dataset["files"]:
            if Path(spec["name"]).name != spec["name"] or not re.fullmatch(
                r"[0-9a-f]{40}", dataset["revision"]
            ):
                raise ValueError("invalid_catalog")
            state = inspect_file(args.output / name, spec, reuse)
            plan.append(
                {"dataset": name, "file": spec["name"], "bytes": spec["bytes"], **state}
            )
            tasks.append((name, dataset, spec, reuse))
    remaining = sum(r["remaining_bytes"] for r in plan)
    print(
        json.dumps(
            {
                "mode": "execute" if args.execute else "offline_plan",
                "files": plan,
                "remaining_download_MB": round(remaining / 1e6, 6),
                "output": str(args.output),
            },
            indent=2,
        )
    )
    if remaining > int(args.max_mb * 1e6):
        raise ValueError("selected_files_exceed_download_budget")
    if not args.execute:
        return
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(args.output / ".download.lock", os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        budget = {"remaining": int(args.max_mb * 1e6)}
        with httpx.Client(
            timeout=args.timeout, follow_redirects=True, trust_env=not args.direct
        ) as client:
            for name, dataset, spec, reuse in tasks:
                result = download(client, args.output / name, spec, budget, reuse)
                print(f"{name}/{spec['name']}: {result['action']}", flush=True)
            for name in dict.fromkeys(args.dataset):
                save(
                    args.output / name / "download-manifest.json",
                    {
                        "dataset": name,
                        "revision": catalog[name]["revision"],
                        "files": catalog[name]["files"],
                        "description": catalog[name]["description"],
                        "extracted": False,
                    },
                )
        print(
            f"Network file-body bytes this run: {int(args.max_mb * 1e6) - budget['remaining']}"
        )
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, httpx.HTTPError) as exc:
        print(
            str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
            file=sys.stderr,
        )
        sys.exit(2)
